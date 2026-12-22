"""Regression tests for Wave 4A Opus 5.6 K6517B blockers + Polling *IDN?.

Reproduces and verifies fixes for every K6517B blocker identified in
Untracked_Stuff/Bug_Audit_2026-12-22/opus56_fix_verification.md:

  - BLOCKER 1 (M1): Polling_K6517B_GUI mid-ramp Stop deadlock (zero Tk calls
    from worker threads, queue-based updates, non-blocking Stop + deferred close)
  - MINOR (*IDN?): Polling_K6517B_GUI rejects non-6517B *IDN? before *RST / HV
  - BLOCKER 2 (M2): Stepped HV ramping (<= 10 V steps, enable at 0 V, ramp down
    on shutdown) across all 7 other K6517B High-Resistance modules (including
    CC34 reconnect() and both IV CLIs)
  - BLOCKER 3 (M3): Honest shutdown confirmation in Polling (dead bus & stuck
    :OUTP? == 1) and Pyro L340/L350 (failed lakeshore close never logs
    "Heater is OFF")
  - BLOCKER 4 (M4): Pyro L340/L350 start_ramp() failure aborts run & turns
    heater OFF; safety cutoff checked even if CSV write fails
  - BLOCKER 5 (M5): Consecutive-invalid RDGST? abort (10 readings) AND
    unconditional finite-temperature safety cutoff (400 K with RDGST?=32 vs
    320 K cutoff) across all 5 K6517B heater loops.
"""

import builtins
import importlib.util
import math
import pathlib
import queue
import sys
import threading
import time
import types
from unittest.mock import MagicMock

import matplotlib
matplotlib.use("Agg")
import pytest  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(rel_path, prefix="w4a_opus_"):
    path = REPO_ROOT / rel_path
    mod_name = prefix + path.stem
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Shared test doubles
# ---------------------------------------------------------------------------

class FakeAdapter:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeK6517B:
    """In-memory Keithley 6517B recording every voltage step, write, and query."""

    def __init__(self, address="GPIB1::27::INSTR", timeout=None,
                 idn="KEITHLEY INSTRUMENTS INC.,MODEL 6517B,12345,A09",
                 dead_on_shutdown=False, outp_readback=None, **kwargs):
        self.address = address
        self.timeout = timeout
        self.id = idn
        self.adapter = FakeAdapter()
        self.writes = []
        self.calls = []
        self.voltage_history = []
        self._source_voltage = 0.0
        self.source_enabled = False
        self.current = 1.0e-10
        self.resistance = 1.0e9
        self.resistance_nplc = None
        self.dead_on_shutdown = dead_on_shutdown
        self.outp_readback = outp_readback
        self._bus_dead = False

    @property
    def source_voltage(self):
        return self._source_voltage

    @source_voltage.setter
    def source_voltage(self, val):
        if self._bus_dead:
            raise IOError("VI_ERROR_TMO: dead bus on source_voltage")
        self._source_voltage = float(val)
        self.voltage_history.append(float(val))
        self.calls.append(("source_voltage", float(val)))

    def reset(self):
        self.calls.append(("reset",))

    def measure_resistance(self):
        self.calls.append(("measure_resistance",))

    def measure_current(self):
        self.calls.append(("measure_current",))

    def write(self, cmd):
        if self._bus_dead:
            raise IOError(f"VI_ERROR_TMO: dead bus on write({cmd!r})")
        self.writes.append(cmd)
        self.calls.append(("write", cmd))

    def ask(self, cmd):
        if self._bus_dead:
            raise IOError(f"VI_ERROR_TMO: dead bus on ask({cmd!r})")
        if cmd == ":OUTP?":
            if self.outp_readback is not None:
                return self.outp_readback
            return "1" if self.source_enabled else "0"
        return "0"

    def enable_source(self):
        if self._bus_dead:
            raise IOError("VI_ERROR_TMO: dead bus on enable_source")
        self.source_enabled = True
        self.calls.append(("enable_source", self._source_voltage))

    def disable_source(self):
        if self._bus_dead or self.dead_on_shutdown:
            raise IOError("VI_ERROR_TMO: dead bus on disable_source")
        self.source_enabled = False
        self.calls.append(("disable_source", self._source_voltage))

    def shutdown(self):
        if self._bus_dead or self.dead_on_shutdown:
            raise IOError("VI_ERROR_TMO: dead bus on shutdown")
        self._source_voltage = 0.0
        self.source_enabled = False
        self.calls.append(("shutdown",))


class StrictMainThreadTkRoot:
    """Simulated Tk root that FAILS immediately if called from a worker thread.

    Reproduces threaded-Tcl deadlock risk: any off-thread `after()` or widget
    access raises AssertionError.
    """

    def __init__(self):
        self.main_tid = threading.get_ident()
        self.scheduled = []  # list of (job_id, fn)
        self._next_id = 1
        self.destroyed = False
        self.off_thread_calls = []

    def _assert_main(self, op):
        if threading.get_ident() != self.main_tid:
            self.off_thread_calls.append((op, threading.current_thread().name))
            raise AssertionError(
                f"Illegal off-thread Tk call root.{op}() from "
                f"{threading.current_thread().name}!"
            )

    def after(self, delay_ms, fn):
        self._assert_main("after")
        jid = self._next_id
        self._next_id += 1
        self.scheduled.append((jid, fn))
        return jid

    def after_cancel(self, jid):
        self._assert_main("after_cancel")
        self.scheduled = [(i, f) for (i, f) in self.scheduled if i != jid]

    def destroy(self):
        self._assert_main("destroy")
        self.destroyed = True

    def pump_once(self):
        self._assert_main("pump_once")
        batch = list(self.scheduled)
        self.scheduled.clear()
        for _, fn in batch:
            fn()


class StrictMainThreadWidget:
    """Widget double that asserts all UI updates happen on the Tk main thread."""

    def __init__(self, main_tid, value=""):
        self.main_tid = main_tid
        self.value = value
        self.configs = []
        self.off_thread_calls = []

    def _check(self, op):
        if threading.get_ident() != self.main_tid:
            self.off_thread_calls.append(op)
            raise AssertionError(f"Illegal off-thread widget.{op}()!")

    def get(self):
        self._check("get")
        return self.value

    def config(self, **kwargs):
        self._check("config")
        self.configs.append(kwargs)

    def itemconfig(self, *args, **kwargs):
        self._check("itemconfig")
        self.configs.append((args, kwargs))


def _make_polling_gui(mod, root, voltage_str="500", visa_str="GPIB1::27::INSTR"):
    tid = root.main_tid
    gui = object.__new__(mod.VoltagePolling_GUI)
    gui.root = root
    gui.is_running = False
    gui._stopping = False
    gui._close_after_stop = False
    gui._stop_from_user = True
    gui._stop_deadline = 0.0
    gui._shutdown_result = None
    gui.start_time = None
    gui.timer_job = None
    gui._queue_job = None
    gui._stop_poll_job = None
    gui.stop_event = threading.Event()
    gui.ui_queue = queue.Queue()
    gui.ramp_thread = None
    gui.voltage_entry = StrictMainThreadWidget(tid, voltage_str)
    gui.keithley_combobox = StrictMainThreadWidget(tid, visa_str)
    gui.start_button = StrictMainThreadWidget(tid)
    gui.stop_button = StrictMainThreadWidget(tid)
    gui.scan_button = StrictMainThreadWidget(tid)
    gui.indicator_canvas = StrictMainThreadWidget(tid)
    gui.indicator_circle = 1
    gui.indicator_label = StrictMainThreadWidget(tid)
    gui.applied_v_label = StrictMainThreadWidget(tid)
    gui.timer_label = StrictMainThreadWidget(tid)
    gui.logs = []

    def _safe_log(msg):
        if threading.get_ident() != tid:
            raise AssertionError(f"Illegal off-thread log(): {msg}")
        gui.logs.append(msg)

    gui.log = _safe_log
    gui.backend = mod.Keithley6517B_Backend()
    return gui


# ===========================================================================
# BLOCKER 1 (M1): Polling_K6517B_GUI mid-ramp Stop — zero deadlock, zero
# off-thread Tk calls, non-blocking Stop + deferred _on_closing
# ===========================================================================

def test_blocker1_polling_mid_ramp_stop_no_deadlock_no_off_thread_tk(monkeypatch):
    """Reproduces Opus M1: target 500 V, Stop mid-ramp around 160 V.

    With a strict main-thread-enforcing Tk root:
      - Zero off-thread Tk calls from the worker thread.
      - stop_polling() returns immediately (never blocks in join() or _lock).
      - Worker cleanly ramps down from ~160 V to 0 V in <= 10 V steps,
        disables output, and closes VISA adapter.
      - GUI finalizes cleanly once main-thread poll detects worker exit.
    """
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    monkeypatch.setattr(mod, "DEFAULT_RAMP_DWELL_S", 0.005)
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    reached_160 = threading.Event()
    fake_k = FakeK6517B()

    orig_setter = FakeK6517B.source_voltage.fset

    def _tracking_setter(self, val):
        orig_setter(self, val)
        if val >= 160.0:
            reached_160.set()

    monkeypatch.setattr(
        FakeK6517B, "source_voltage",
        property(FakeK6517B.source_voltage.fget, _tracking_setter))

    # Avoid the 1 s reset sleep while keeping ramp dwell real
    real_sleep = time.sleep
    monkeypatch.setattr(
        mod.time, "sleep",
        lambda s: real_sleep(0.002) if s < 0.5 else None)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, timeout=None: fake_k)

    root = StrictMainThreadTkRoot()
    gui = _make_polling_gui(mod, root, voltage_str="500")
    gui.start_polling()

    assert reached_160.wait(timeout=5.0), "Ramp worker never reached 160 V!"
    # Press Stop on Tk main thread mid-ramp — MUST NOT block!
    t0 = time.monotonic()
    gui.stop_polling(from_user=True)
    stop_elapsed = time.monotonic() - t0
    assert stop_elapsed < 0.25, f"stop_polling() blocked Tk thread for {stop_elapsed:.2f}s!"
    assert gui._stopping is True

    # Pump main-thread callbacks until shutdown finalizes
    deadline = time.monotonic() + 5.0
    while gui._stopping and time.monotonic() < deadline:
        root.pump_once()
        real_sleep(0.01)

    assert gui._stopping is False, "GUI never finished stopping!"
    assert root.off_thread_calls == [], f"Off-thread Tk calls: {root.off_thread_calls}"
    assert fake_k.source_voltage == 0.0
    assert fake_k.source_enabled is False
    assert fake_k.adapter.closed is True
    assert max(fake_k.voltage_history) < 500.0, "Ramp did not abort before 500 V!"
    # Every step delta up and down must be <= 10 V
    for a, b in zip(fake_k.voltage_history, fake_k.voltage_history[1:]):
        assert abs(b - a) <= 10.0 + 1e-9, f"Unsafe voltage jump {a} -> {b}!"
    assert any("Voltage ramped to 0 V and OFF" in m for m in gui.logs)


def test_blocker1_polling_on_closing_mid_ramp_defers_destroy(monkeypatch):
    """Closing the window mid-ramp must NOT deadlock or destroy before HV OFF."""
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    monkeypatch.setattr(mod, "DEFAULT_RAMP_DWELL_S", 0.005)
    monkeypatch.setattr(mod.messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    reached_100 = threading.Event()
    fake_k = FakeK6517B()
    orig_setter = FakeK6517B.source_voltage.fset

    def _tracking_setter(self, val):
        orig_setter(self, val)
        if val >= 100.0:
            reached_100.set()

    monkeypatch.setattr(
        FakeK6517B, "source_voltage",
        property(FakeK6517B.source_voltage.fget, _tracking_setter))

    real_sleep = time.sleep
    monkeypatch.setattr(
        mod.time, "sleep",
        lambda s: real_sleep(0.002) if s < 0.5 else None)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, timeout=None: fake_k)

    root = StrictMainThreadTkRoot()
    gui = _make_polling_gui(mod, root, voltage_str="400")
    gui.start_polling()
    assert reached_100.wait(timeout=5.0)

    gui._on_closing()
    # Must NOT have destroyed prematurely while worker is still ramping down
    deadline = time.monotonic() + 5.0
    while not root.destroyed and time.monotonic() < deadline:
        root.pump_once()
        real_sleep(0.01)

    assert root.destroyed is True
    assert fake_k.source_voltage == 0.0
    assert fake_k.source_enabled is False
    assert fake_k.adapter.closed is True


def test_blocker1_polling_real_tk_mid_ramp_stop_500v_at_160v(monkeypatch):
    """Exact Opus M1 reproduction with real tkinter.Tk(): 500 V target, Stop at 160 V."""
    import tkinter as tk
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError:
        pytest.skip("Tk display unavailable in this environment")

    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    monkeypatch.setattr(mod, "DEFAULT_RAMP_DWELL_S", 0.01)
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: None)

    reached_160 = threading.Event()
    fake_k = FakeK6517B()
    orig_setter = FakeK6517B.source_voltage.fset

    def _tracking_setter(self, val):
        orig_setter(self, val)
        if val >= 160.0:
            reached_160.set()

    monkeypatch.setattr(
        FakeK6517B, "source_voltage",
        property(FakeK6517B.source_voltage.fget, _tracking_setter))

    real_sleep = time.sleep
    monkeypatch.setattr(
        mod.time, "sleep",
        lambda s: real_sleep(0.005) if s < 0.5 else None)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, timeout=None: fake_k)

    try:
        gui = mod.VoltagePolling_GUI(root)
        gui.voltage_entry.insert(0, "500")
        gui.keithley_combobox["values"] = ("GPIB1::27::INSTR",)
        gui.keithley_combobox.set("GPIB1::27::INSTR")

        gui.start_polling()
        assert reached_160.wait(timeout=5.0), "Worker never reached 160 V!"

        # Press Stop mid-ramp on real Tk thread — MUST NOT freeze!
        t0 = time.monotonic()
        gui.stop_polling(from_user=True)
        assert time.monotonic() - t0 < 0.3, "stop_polling() blocked real Tk thread!"

        deadline = time.monotonic() + 5.0
        while (gui._stopping or (gui.ramp_thread and gui.ramp_thread.is_alive())) \
                and time.monotonic() < deadline:
            root.update()
            real_sleep(0.01)

        assert gui._stopping is False
        assert fake_k.source_voltage == 0.0
        assert fake_k.source_enabled is False
        assert fake_k.adapter.closed is True
        assert max(fake_k.voltage_history) < 500.0
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass


# ===========================================================================
# MINOR (*IDN?): Polling_K6517B_GUI checks *IDN? before *RST / HV
# ===========================================================================

@pytest.mark.parametrize(
    "bad_idn",
    [
        "LSCI,MODEL350,12345,1.0",
        "KEYSIGHT TECHNOLOGIES,E4980A,MY1234,A.02",
        "",
    ],
)
def test_minor_polling_rejects_wrong_idn_before_rst_and_closes_session(monkeypatch, bad_idn):
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    fake_k = FakeK6517B(idn=bad_idn)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, timeout=None: fake_k)

    be = mod.Keithley6517B_Backend()
    with pytest.raises(ConnectionError, match="not a Keithley 6517B"):
        be.initialize_instruments({"keithley_visa": "GPIB1::12::INSTR", "voltage": 500.0})

    assert ("reset",) not in fake_k.calls, "*RST was sent to wrong instrument!"
    assert not fake_k.source_enabled
    assert fake_k.voltage_history == []
    assert fake_k.adapter.closed is True, "VISA handle leaked on *IDN? mismatch!"
    assert be.keithley is None and be.is_connected is False


# ===========================================================================
# BLOCKER 3 (M3): Honest shutdown confirmation (Polling + Pyro L340 & L350)
# ===========================================================================

def test_blocker3_polling_dead_bus_never_logs_output_off(monkeypatch):
    """Reproduces Opus M3: dead bus at 800 V — EVERY shutdown write fails."""
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    monkeypatch.setattr(mod, "DEFAULT_RAMP_DWELL_S", 0.0)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    infos = []
    errors = []
    monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: infos.append(a))
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: errors.append(a))

    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, timeout=None: fake_k)

    root = StrictMainThreadTkRoot()
    gui = _make_polling_gui(mod, root, voltage_str="800")
    gui.start_polling()

    # Wait for ramp to reach 800 V
    gui.ramp_thread.join(timeout=5.0)
    root.pump_once()
    assert fake_k.source_voltage == 800.0
    assert fake_k.source_enabled is True

    # Kill the GPIB bus completely while sample is live at 800 V
    fake_k._bus_dead = True

    gui.stop_polling(from_user=True)
    deadline = time.monotonic() + 5.0
    while gui._stopping and time.monotonic() < deadline:
        root.pump_once()
        time.sleep(0.01)

    assert gui._stopping is False
    combined_logs = "\n".join(gui.logs)
    assert "Voltage ramped to 0 V and OFF" not in combined_logs
    assert "HIGH VOLTAGE OUTPUT OFF NOT CONFIRMED" in combined_logs
    assert infos == [], f"False success dialog shown: {infos}"
    assert errors, "Must show CRITICAL error dialog when HV OFF is unconfirmed!"
    assert "NOT CONFIRMED" in str(errors[0]).upper()


def test_blocker3_polling_outp_readback_stuck_on_flags_unconfirmed(monkeypatch):
    """Even if writes do not raise, :OUTP? reading back '1' MUST flag unconfirmed."""
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    monkeypatch.setattr(mod, "DEFAULT_RAMP_DWELL_S", 0.0)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    fake_k = FakeK6517B(outp_readback="1")
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, timeout=None: fake_k)

    be = mod.Keithley6517B_Backend()
    be.initialize_instruments({"keithley_visa": "GPIB1::27::INSTR", "voltage": 200.0})
    be.set_voltage(200.0, dwell_s=0.0)
    confirmed, msg = be.close_instruments()
    assert confirmed is False
    assert "NOT CONFIRMED" in msg.upper()


def test_blocker3_polling_ramp_error_with_dead_bus_never_claims_safe_off(monkeypatch):
    mod = _load("pica/keithley/k6517b/Pyroelectricity/Polling_K6517B_GUI.py")
    monkeypatch.setattr(mod, "PYMEASURE_AVAILABLE", True)
    errors = []
    monkeypatch.setattr(mod.messagebox, "showerror", lambda *a, **k: errors.append(a))

    root = StrictMainThreadTkRoot()
    gui = _make_polling_gui(mod, root, voltage_str="500")
    gui.is_running = True
    gui._on_ramp_error("VISA write timeout", confirmed=False, shutdown_msg="dead bus")

    assert errors
    err_str = " ".join(str(x) for x in errors[0])
    assert "aborted safely (output OFF)" not in err_str
    assert "UNCONFIRMED" in err_str.upper()


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_blocker3_pyro_failed_heater_off_never_logs_heater_is_off(rel_path):
    """Reproduces Opus M3 (Pyro half): non-empty close_errs -> CRITICAL warning."""
    mod = _load(rel_path)
    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.is_running = True
    gui.experiment_state = "ramping"
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.measurement_thread = None
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()

    class _FailCloseBackend:
        def close_instruments(self):
            return ["Lakeshore heater-off warning: VI_ERROR_TMO"]

    gui.backend = _FailCloseBackend()
    gui.stop_measurement("stopped by user")

    combined = "\n".join(gui.logs)
    assert "Heater is OFF" not in combined
    assert "CRITICAL: HEATER OFF NOT CONFIRMED" in combined


# ===========================================================================
# BLOCKER 2 (M2): Stepped HV ramping across ALL 7 High-Resistance modules
# ===========================================================================

@pytest.mark.parametrize(
    "rel_path,is_cc34",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Sensing_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Sensing_GUI.py", False),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_CC34_T_Sensing_GUI.py", True),
    ],
)
@pytest.mark.parametrize("target_v", [500.0, -500.0])
def test_blocker2_rt_modules_stepped_hv_ramp_up_and_down(rel_path, is_cc34, target_v, monkeypatch):
    """500 V / -500 V must NEVER jump in one step: enable at 0 V, step <= 10 V up & down."""
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    fake_k = FakeK6517B()
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k)

    if is_cc34:
        class _FakeCC:
            def __init__(self, addr):
                self.heater_query = "HEATER:OUTPWR?"

            def verify_units(self, ch):
                pass

            def probe_heater_command(self, loop):
                pass

            def close(self):
                pass

        monkeypatch.setattr(mod, "Cryocon34_Backend", _FakeCC)
        params = {
            "cryocon_visa": "GPIB0::23::INSTR",
            "keithley_visa": "GPIB0::27::INSTR",
            "source_voltage": target_v,
            "delay": 0.0,
        }
    else:
        class _FakeLS:
            MAX_CURRENT_CODES = {3: "1.0 A"}
            idn = "LSCI,MODEL340,1,1"
            control_input = "A"
            instrument = MagicMock()

            def __init__(self, addr):
                pass

            def reset_and_clear(self):
                pass

            def clear_status(self):
                pass

            def setup_heater(self, *a):
                pass

            def prepare_loop(self, inp):
                return {"sp_limit": 400.0, "max_current": 3, "max_range": 5}

            def is_model_340(self):
                return True

            def configure_for_monitoring(self, heater_off=True):
                return 0

            def close(self):
                pass

        if hasattr(mod, "Lakeshore350_Backend"):
            monkeypatch.setattr(mod, "Lakeshore350_Backend", _FakeLS)
        if hasattr(mod, "Lakeshore340_Backend"):
            monkeypatch.setattr(mod, "Lakeshore340_Backend", _FakeLS)
        params = {
            "lakeshore_visa": "GPIB0::12::INSTR",
            "keithley_visa": "GPIB0::27::INSTR",
            "source_voltage": target_v,
            "delay": 0.0,
            "input": "A",
            "heater_off": True,
        }

    be = mod.Combined_Backend()
    be.initialize_instruments(params)

    assert ":SOURce:VOLTage:RANGe 1000" in fake_k.writes
    assert ("enable_source", 0.0) in fake_k.calls, "Output must enable at 0 V!"
    up_hist = list(fake_k.voltage_history)
    assert up_hist[0] == 0.0
    assert up_hist[-1] == target_v
    assert len(up_hist) >= 50, f"Expected >=50 steps for {target_v} V, got {len(up_hist)}"
    for a, b in zip(up_hist, up_hist[1:]):
        assert abs(b - a) <= 10.0 + 1e-9, f"Unsafe ramp-up jump {a} -> {b}!"

    # Ramp down on close_instruments()
    pre_close_len = len(fake_k.voltage_history)
    be.close_instruments()
    down_hist = fake_k.voltage_history[pre_close_len:]
    assert down_hist and down_hist[-1] == 0.0
    prev = target_v
    for v in down_hist:
        assert abs(v - prev) <= 10.0 + 1e-9, f"Unsafe ramp-down jump {prev} -> {v}!"
        prev = v
    assert fake_k.adapter.closed is True

    # For CC34, verify reconnect() ALSO uses stepped ramping for 500 V
    if is_cc34:
        fake_k2 = FakeK6517B()
        monkeypatch.setattr(mod, "Keithley6517B", lambda addr, **kw: fake_k2)
        be.params = params
        be.reconnect()
        assert ("enable_source", 0.0) in fake_k2.calls
        assert fake_k2.voltage_history[-1] == target_v
        for a, b in zip(fake_k2.voltage_history, fake_k2.voltage_history[1:]):
            assert abs(b - a) <= 10.0 + 1e-9, f"CC34 reconnect jump {a} -> {b}!"
        be.close_instruments()


def test_blocker2_cli_l350_t_control_stepped_hv_ramp_up_and_down(monkeypatch, tmp_path):
    mod = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    fake_k = FakeK6517B()

    class _FakeLS:
        def __init__(self, addr):
            pass

        def reset_and_clear(self):
            pass

        def setup_heater(self, *a):
            pass

        def start_ramp(self, *a, **k):
            pass

        def close(self):
            pass

    monkeypatch.setattr(mod.tk, "Tk", lambda: MagicMock())
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "rt.csv"))
    monkeypatch.setattr(mod, "get_user_parameters", lambda: (300.0, 310.0, 2.0, 320.0, 500.0, 0.0))
    monkeypatch.setattr(mod, "Lakeshore350", _FakeLS)
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr: fake_k)
    monkeypatch.setattr(mod, "stabilize_temperature", lambda ls, t: None)
    monkeypatch.setattr(mod, "run_measurement_loop", lambda *a, **k: None)
    monkeypatch.setattr(mod.plt, "ion", lambda: None)
    monkeypatch.setattr(mod.plt, "ioff", lambda: None)
    monkeypatch.setattr(mod.plt, "show", lambda: None)

    mod.main()

    assert ":SOURce:VOLTage:RANGe 1000" in fake_k.writes
    assert ("enable_source", 0.0) in fake_k.calls
    vh = fake_k.voltage_history
    assert vh[0] == 0.0 and max(vh) == 500.0 and vh[-1] == 0.0
    for a, b in zip(vh, vh[1:]):
        assert abs(b - a) <= 10.0 + 1e-9, f"CLI L350 unsafe HV jump {a} -> {b}!"


def test_blocker2_cli_simple_iv_stepped_hv_ramp_to_start_between_points_and_down(
    monkeypatch, tmp_path
):
    mod = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_Simple_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    fake_k = FakeK6517B()
    csv_path = str(tmp_path / "iv.csv")
    monkeypatch.setattr(
        mod, "get_sweep_parameters",
        lambda: (-500.0, 500.0, 3, 0.0, csv_path))
    monkeypatch.setattr(mod, "Keithley6517B", lambda addr: fake_k)
    monkeypatch.setattr(mod, "plot_results", lambda data: None)

    mod.main()

    assert ":SOURce:VOLTage:RANGe 1000" in fake_k.writes
    assert ("enable_source", 0.0) in fake_k.calls
    vh = fake_k.voltage_history
    assert vh[0] == 0.0 and min(vh) == -500.0 and max(vh) == 500.0 and vh[-1] == 0.0
    for a, b in zip(vh, vh[1:]):
        assert abs(b - a) <= 10.0 + 1e-9, f"Simple IV CLI unsafe HV jump {a} -> {b}!"


# ===========================================================================
# BLOCKER 4 (M4): Pyro L340 & L350 start_ramp() failure aborts run & heater OFF
#                 + safety cutoff enforced even on CSV write error
# ===========================================================================

@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_blocker4_pyro_start_ramp_failure_aborts_run_and_turns_heater_off(rel_path):
    """Reproduces Opus M4: start_ramp() raises -> MUST NOT enter 'ramping' or leave heater on."""
    mod = _load(rel_path)
    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.root = MagicMock()
    gui.is_running = True
    gui.experiment_state = "stabilizing"
    gui.start_time = None
    gui.last_htr_error = 0
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.measurement_thread = None
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()

    closed = []

    class _FailRampBackend:
        control_input = "A"
        params = {
            "start_temp": 300.0,
            "end_temp": 350.0,
            "rate": 5.0,
            "safety_cutoff": 380.0,
        }

        def start_ramp(self):
            raise RuntimeError("RANGE 5 did not stick")

        def close_instruments(self):
            closed.append(True)
            return []

    gui.backend = _FailRampBackend()
    # Queue a stabilized reading at 300.5 K -> triggers start_ramp()
    gui.data_queue.put((300.5, 1.0e-11, "stabilizing", 0, 0, "No error"))
    gui._process_data_queue()

    assert gui.experiment_state == "idle", f"State leaked into {gui.experiment_state!r}!"
    assert gui.is_running is False
    assert gui.stop_event.is_set()
    assert closed == [True], "close_instruments() (heater OFF) was not called!"
    assert gui.start_time is None


@pytest.mark.parametrize(
    "rel_path",
    [
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py",
        "pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py",
    ],
)
def test_blocker4_pyro_csv_write_error_never_skips_safety_cutoff(rel_path, monkeypatch):
    """Locked CSV (e.g. open in Excel) MUST NOT prevent safety cutoff from firing."""
    mod = _load(rel_path)
    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.root = MagicMock()
    gui.is_running = True
    gui.experiment_state = "ramping"
    gui.start_time = time.time() - 10.0
    gui.last_htr_error = 0
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.measurement_thread = None
    gui.data_filepath = "locked_by_excel.csv"
    gui.data_storage = {"time": [], "temperature": [], "current": []}
    gui.line_main = MagicMock()
    gui.line_sub1 = MagicMock()
    gui.line_sub2 = MagicMock()
    gui.axes = [MagicMock(), MagicMock(), MagicMock()]
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None

    closed = []

    class _Be:
        control_input = "A"
        params = {"start_temp": 300.0, "end_temp": 350.0, "safety_cutoff": 380.0}

        def close_instruments(self):
            closed.append(True)
            return []

    gui.backend = _Be()

    real_open = builtins.open

    def _fail_locked(path, *a, **k):
        if "locked_by_excel.csv" in str(path):
            raise PermissionError("CSV open in Excel")
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", _fail_locked)

    gui._process_ramping_state(
        385.0, 1.0e-11, gui.backend.params, rd_text="temp overrange")
    assert gui.is_running is False
    assert closed == [True]


# ===========================================================================
# BLOCKER 5 (M5): 400 K overrange cutoff (RDGST?=32 vs 320 K cutoff) AND
# 10 consecutive invalid RDGST? abort across ALL 5 K6517B heater loops
# ===========================================================================

@pytest.mark.parametrize(
    "rel_path,is_l340",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", True),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", False),
    ],
)
def test_blocker5_rt_control_overrange_400k_triggers_cutoff_immediately(rel_path, is_l340, monkeypatch):
    """Reproduces Opus M5 exact case: RDGST?=32, T=400 K vs 320 K cutoff."""
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.is_stabilizing = False
    gui.is_running = True
    gui.last_htr_error = 0
    gui.start_time = time.time()
    class _FastWaitEvent(threading.Event):
        def wait(self, timeout=None):
            return self.is_set()

    gui.data_queue = queue.Queue()
    gui.stop_event = _FastWaitEvent()

    calls = {"meas": 0, "closed": 0}

    class _FakeLS:
        control_input = "A"

        def get_temperature(self, *a):
            return 400.0

        def get_reading_status(self, *a):
            return 32  # temp overrange

        def get_heater_status(self, *a):
            return (0, "No error") if is_l340 else 0

        def get_heater_output(self, *a):
            return 50.0

        def set_heater_range(self, *a):
            pass

        def start_ramp(self, *a, **k):
            pass

        def close(self):
            calls["closed"] += 1

    be = mod.Combined_Backend()
    be.lakeshore = _FakeLS()
    be.keithley = FakeK6517B()
    be.params = {
        "start_temp": 300.0,
        "end_temp": 310.0,
        "rate": 5.0,
        "cutoff": 320.0,
        "source_voltage": 10.0,
        "delay": 0.0,
    }
    orig_get = be.get_measurement

    def _counting_get(*a, **k):
        calls["meas"] += 1
        if calls["meas"] > 20:
            raise AssertionError("Infinite loop — cutoff never fired!")
        return orig_get(*a, **k)

    be.get_measurement = _counting_get
    gui.backend = be

    gui._measurement_worker(gui.data_queue)

    assert calls["meas"] == 1, f"Cutoff must trigger on 1st 400 K reading, ran {calls['meas']}!"
    assert calls["closed"] == 1, "Heater was not shut down on 400 K overrange cutoff!"
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert "CUTOFF" in items


@pytest.mark.parametrize(
    "rel_path,is_l340",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", True),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", False),
    ],
)
def test_blocker5_rt_control_10_consecutive_invalid_rdgst_aborts_and_shuts_down(
    rel_path, is_l340, monkeypatch
):
    """10 consecutive invalid readings (RDGST?=16, T=200 K) MUST abort & shut down heater."""
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.is_stabilizing = False
    gui.is_running = True
    gui.last_htr_error = 0
    gui.start_time = time.time()
    class _FastWaitEvent(threading.Event):
        def wait(self, timeout=None):
            return self.is_set()

    gui.data_queue = queue.Queue()
    gui.stop_event = _FastWaitEvent()

    calls = {"meas": 0, "closed": 0}

    class _FakeLS:
        control_input = "A"

        def get_temperature(self, *a):
            return 200.0  # below cutoff, but invalid RDGST

        def get_reading_status(self, *a):
            return 16  # temp underrange

        def get_heater_status(self, *a):
            return (0, "No error") if is_l340 else 0

        def get_heater_output(self, *a):
            return 50.0

        def set_heater_range(self, *a):
            pass

        def start_ramp(self, *a, **k):
            pass

        def close(self):
            calls["closed"] += 1

    be = mod.Combined_Backend()
    be.lakeshore = _FakeLS()
    be.keithley = FakeK6517B()
    be.params = {
        "start_temp": 300.0,
        "end_temp": 310.0,
        "rate": 5.0,
        "cutoff": 320.0,
        "source_voltage": 10.0,
        "delay": 0.0,
    }
    orig_get = be.get_measurement

    def _counting_get(*a, **k):
        calls["meas"] += 1
        if calls["meas"] > 20:
            raise AssertionError("Infinite loop — 10-invalid abort never fired!")
        return orig_get(*a, **k)

    be.get_measurement = _counting_get
    gui.backend = be

    gui._measurement_worker(gui.data_queue)

    assert calls["meas"] == mod.MAX_CONSECUTIVE_INVALID_READINGS == 10
    assert calls["closed"] == 1, "Heater was not shut down after 10 invalid readings!"
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert any(isinstance(x, RuntimeError) and "10 consecutive invalid" in str(x) for x in items)


@pytest.mark.parametrize(
    "rel_path,is_l340",
    [
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", True),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", False),
    ],
)
def test_blocker5_pyro_worker_overrange_400k_and_10_invalid_abort(rel_path, is_l340, monkeypatch):
    """Both Pyro workers must abort on 400 K overrange AND on 10 consecutive NaN/invalid readings."""
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # Case A: 400 K with RDGST?=32 against 320 K cutoff -> immediate cutoff on 1st sample
    gui1 = object.__new__(mod.PyroelectricAppGUI)
    gui1.is_running = True
    gui1.experiment_state = "ramping"
    gui1.data_queue = queue.Queue()
    gui1.stop_event = None
    closed1 = []
    count1 = [0]

    class _OverrangeBackend:
        params = {"start_temp": 290.0, "end_temp": 310.0, "safety_cutoff": 320.0}
        last_reading_status = 32
        last_heater_status = (0, "No error")

        def get_measurement(self):
            count1[0] += 1
            if count1[0] > 20:
                raise AssertionError("Infinite loop on 400 K overrange!")
            if is_l340:
                return 400.0, 1.0e-11, 32, 0, "No error"
            return 400.0, 1.0e-11

        def close_instruments(self):
            closed1.append(True)
            return []

    gui1.backend = _OverrangeBackend()
    gui1._measurement_worker(gui1.data_queue)
    assert count1[0] == 1
    assert closed1 == [True]
    items1 = []
    while not gui1.data_queue.empty():
        items1.append(gui1.data_queue.get_nowait())
    assert any(isinstance(x, tuple) and x and x[0] == "SAFETY_CUTOFF" for x in items1)

    # Case B: 10 consecutive NaN/invalid readings -> abort at exactly 10 & shut down heater
    gui2 = object.__new__(mod.PyroelectricAppGUI)
    gui2.is_running = True
    gui2.experiment_state = "ramping"
    gui2.data_queue = queue.Queue()
    gui2.stop_event = None
    closed2 = []
    count2 = [0]

    class _NanBackend:
        params = {"start_temp": 290.0, "end_temp": 310.0, "safety_cutoff": 320.0}
        last_reading_status = 1
        last_heater_status = (-1, "no HTRST? reply (VISA error)")

        def get_measurement(self):
            count2[0] += 1
            if count2[0] > 20:
                raise AssertionError("Infinite loop on repeated NaN/invalid readings!")
            if is_l340:
                return float("nan"), float("nan"), 1, -1, "VISA error"
            return float("nan"), float("nan")

        def close_instruments(self):
            closed2.append(True)
            return []

    gui2.backend = _NanBackend()
    gui2._measurement_worker(gui2.data_queue)
    assert count2[0] == mod.MAX_CONSECUTIVE_INVALID_READINGS == 10
    assert closed2 == [True]
    items2 = []
    while not gui2.data_queue.empty():
        items2.append(gui2.data_queue.get_nowait())
    assert any(isinstance(x, tuple) and x and x[0] == "INVALID_ABORT" for x in items2)


def test_blocker5_cli_l350_t_control_overrange_400k_and_10_invalid_abort(monkeypatch, tmp_path):
    """IV_K6517B_L350_T_Control CLI must abort on 400 K overrange AND on 10 invalid readings."""
    mod = _load(
        "pica/keithley/k6517b/High_Resistance/Instrument_Control/"
        "IV_K6517B_L350_T_Control_Instrument_Control.py"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.plt, "ion", lambda: None)

    class _FakeAx:
        def plot(self, *a, **k):
            return (MagicMock(),)

        def set_xlabel(self, *a):
            pass

        def set_ylabel(self, *a):
            pass

        def set_title(self, *a):
            pass

        def grid(self, *a, **k):
            pass

        def set_yscale(self, *a):
            pass

        def relim(self):
            pass

        def autoscale_view(self):
            pass

    fake_fig = MagicMock()
    monkeypatch.setattr(mod.plt, "subplots", lambda *a, **k: (fake_fig, (_FakeAx(), _FakeAx())))

    # Case A: 400 K with RDGST?=32 vs 320 K cutoff -> breaks on 1st sample & turns heater OFF
    ls_a = MagicMock()
    ls_a.instrument = MagicMock()
    reads_a = [0]

    def _get_t_a(s):
        reads_a[0] += 1
        if reads_a[0] > 20:
            raise AssertionError("CLI loop did not cut off on 400 K overrange!")
        return 400.0

    ls_a.get_temperature.side_effect = _get_t_a
    ls_a.get_reading_status.return_value = 32
    ls_a.get_heater_output.return_value = 50.0

    mod.run_measurement_loop(
        ls_a, FakeK6517B(), str(tmp_path / "cli_a.csv"),
        end_temp=310.0, safety_cutoff=320.0, source_voltage=10.0, delay=0.0)
    assert reads_a[0] == 1
    ls_a.set_heater_range.assert_called_with(mod.HEATER_OUTPUT, "off")
    ls_a.instrument.write.assert_called_with(f"RAMP {mod.HEATER_OUTPUT},0,0")

    # Case B: 10 consecutive invalid RDGST?=16 below cutoff -> aborts at 10 & turns heater OFF
    ls_b = MagicMock()
    ls_b.instrument = MagicMock()
    reads_b = [0]

    def _get_t_b(s):
        reads_b[0] += 1
        if reads_b[0] > 20:
            raise AssertionError("CLI loop did not abort after 10 invalid readings!")
        return 200.0

    ls_b.get_temperature.side_effect = _get_t_b
    ls_b.get_reading_status.return_value = 16
    ls_b.get_heater_output.return_value = 50.0

    mod.run_measurement_loop(
        ls_b, FakeK6517B(), str(tmp_path / "cli_b.csv"),
        end_temp=310.0, safety_cutoff=320.0, source_voltage=10.0, delay=0.0)
    assert reads_b[0] == mod.MAX_CONSECUTIVE_INVALID_READINGS == 10
    ls_b.set_heater_range.assert_called_with(mod.HEATER_OUTPUT, "off")
    ls_b.instrument.write.assert_called_with(f"RAMP {mod.HEATER_OUTPUT},0,0")

    # Case C: stabilize_temperature ALSO aborts after 10 consecutive invalid readings
    ls_c = MagicMock()
    ls_c.instrument = MagicMock()
    ls_c.get_temperature.return_value = float("nan")
    ls_c.get_reading_status.return_value = 1
    with pytest.raises(RuntimeError, match="10 consecutive invalid"):
        mod.stabilize_temperature(ls_c, 300.0)
    ls_c.set_heater_range.assert_called_with(mod.HEATER_OUTPUT, "off")
    ls_c.instrument.write.assert_called_with(f"RAMP {mod.HEATER_OUTPUT},0,0")


# ===========================================================================
# OPUS PASS-2 RE-VERIFICATION (R1 & R2):
# R1: Pyro L340 & L350 real-worker auto-aborts (400 K cutoff & 10 invalid on
#     dead bus) with failing heater-off writes MUST report CRITICAL unconfirmed
#     and NEVER log "Heater is OFF" or overwrite the CRITICAL title.
# R2: RT_K6517B_L340_T_Control_GUI stop_ramp() sends RANGE 0 FIRST in its own
#     try/except and reports unconfirmed heater/HV shutdown honestly.
# ===========================================================================

@pytest.mark.parametrize(
    "rel_path,is_l340",
    [
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L340_GUI.py", True),
        ("pica/keithley/k6517b/Pyroelectricity/Pyroelectric_K6517B_L350_GUI.py", False),
    ],
)
@pytest.mark.parametrize("scenario", ["cutoff_400k", "dead_bus_10_invalid"])
def test_r1_pyro_real_worker_failed_heater_off_reports_critical_never_heater_is_off(
    rel_path, is_l340, scenario, monkeypatch, tmp_path
):
    """Exact reproduction of Opus Pass-2 R1 with real worker, real close_instruments(),
    and real _process_data_queue()."""
    mod = _load(rel_path)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    class _DeadWriteLS:
        def query(self, cmd):
            if scenario == "dead_bus_10_invalid":
                raise mod.pyvisa.errors.VisaIOError(-1073807339)
            if "KRDG?" in cmd:
                return "400.0"
            if "RDGST?" in cmd:
                return "32"
            if "HTRST?" in cmd:
                return "0"
            return "0"

        def write(self, cmd):
            raise OSError(f"GPIB bus dead on {cmd}")

        def close(self):
            raise OSError("GPIB close failed")

    be = mod.PyroelectricBackend.__new__(mod.PyroelectricBackend)
    be._lock = threading.RLock()
    be._last_shutdown_errors = []
    be.control_input = "A"
    be.last_reading_status = 0
    be.last_heater_status = (0, "No error")
    be.params = {
        "start_temp": 290.0,
        "end_temp": 310.0,
        "rate": 5.0,
        "safety_cutoff": 320.0,
    }
    be.lakeshore = _DeadWriteLS()
    be.keithley = FakeK6517B()

    gui = object.__new__(mod.PyroelectricAppGUI)
    gui.root = MagicMock()
    gui.backend = be
    gui.is_running = True
    gui.experiment_state = "ramping"
    gui.start_time = time.time() - 5.0
    gui.last_htr_error = 0
    gui._consecutive_invalid_readings = 0
    gui.data_filepath = str(tmp_path / f"pyro_{scenario}.csv")
    with open(gui.data_filepath, "w", newline="") as f:
        f.write("Time (s),Temperature (K),Current (A)\n")
    gui.data_storage = {"time": [], "temperature": [], "current": []}
    gui.line_main = MagicMock()
    gui.line_sub1 = MagicMock()
    gui.line_sub2 = MagicMock()
    gui.axes = [MagicMock(), MagicMock(), MagicMock()]
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    class _FastWaitEvent(threading.Event):
        def wait(self, timeout=None):
            return self.is_set()

    gui.data_queue = queue.Queue()
    gui.stop_event = _FastWaitEvent()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None

    # Run the REAL worker thread to completion (just like a live unattended run)
    worker = threading.Thread(
        target=gui._measurement_worker, args=(gui.data_queue,), daemon=True
    )
    gui.measurement_thread = worker
    worker.start()
    worker.join(timeout=5.0)
    assert not worker.is_alive(), "Worker thread hung!"

    # Now poll _process_data_queue() in the GUI thread (plain reading arrives first!)
    gui._process_data_queue()

    joined = "\n".join(gui.logs)
    assert "Heater is OFF" not in joined, (
        f"False 'Heater is OFF' logged in {scenario}!\nLogs:\n{joined}"
    )
    assert "CRITICAL: HEATER OFF NOT CONFIRMED" in joined, (
        f"Missing CRITICAL warning in {scenario}!\nLogs:\n{joined}"
    )
    last_title = gui.ax_main.set_title.call_args[0][0]
    assert "CRITICAL: HEATER OFF NOT CONFIRMED" in last_title

    # Verify _handle_worker_thread_error also preserves CRITICAL title when unconfirmed
    gui.is_running = True
    gui._handle_worker_thread_error(RuntimeError("bus crashed"))
    err_title = gui.ax_main.set_title.call_args[0][0]
    assert "CRITICAL: HEATER OFF NOT CONFIRMED" in err_title
    assert "heater off (see console)" not in err_title


def test_r2_rt_l340_stop_ramp_sends_range_0_first_and_reports_unconfirmed_shutdown(
    monkeypatch,
):
    """Opus Pass-2 R2: RANGE 0 must be sent BEFORE RAMP 1,0,0 in separate try blocks,
    and failed heater-off during 400 K cutoff must report CRITICAL unconfirmed."""
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    # Part 1: RAMP 1,0,0 raises, but RANGE 0 was ALREADY sent first and VISA still closes
    writes_1 = []
    closed_1 = []

    class _InstFailRamp:
        def write(self, cmd):
            writes_1.append(cmd)
            if cmd.startswith("RAMP"):
                raise OSError("RAMP write failed")

        def close(self):
            closed_1.append(True)

    ls1 = mod.Lakeshore340_Backend.__new__(mod.Lakeshore340_Backend)
    ls1.instrument = _InstFailRamp()
    errs1 = ls1.close()
    assert writes_1 == ["RANGE 0", "RAMP 1,0,0"], f"Wrong order: {writes_1}"
    assert closed_1 == [True], "VISA handle was leaked when RAMP write failed!"
    assert ls1.instrument is None
    assert errs1 and any("RAMP 1,0,0 failed" in e for e in errs1)

    # Part 2: RANGE 0 raises -> RAMP 1,0,0 still attempted, VISA closed, and GUI cutoff
    # handler logs CRITICAL instead of "Heater is OFF"
    writes_2 = []
    closed_2 = []

    class _InstFailRange:
        def write(self, cmd):
            writes_2.append(cmd)
            if cmd.startswith("RANGE"):
                raise OSError("RANGE 0 bus failure")

        def close(self):
            closed_2.append(True)

    ls2 = mod.Lakeshore340_Backend.__new__(mod.Lakeshore340_Backend)
    ls2.instrument = _InstFailRange()
    ls2.control_input = "A"

    be = mod.Combined_Backend()
    be.lakeshore = ls2
    be.keithley = FakeK6517B()
    be.params = {
        "start_temp": 300.0,
        "end_temp": 310.0,
        "rate": 5.0,
        "cutoff": 320.0,
        "source_voltage": 10.0,
        "delay": 0.0,
    }

    # Worker calls close_instruments() on 400 K cutoff, then GUI calls _handle_cutoff_event()
    first_errs = be.close_instruments()
    assert writes_2 == ["RANGE 0", "RAMP 1,0,0"]
    assert closed_2 == [True]
    assert first_errs and any("RANGE 0 failed" in e for e in first_errs)

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.backend = be
    gui.is_running = True
    gui.is_stabilizing = False
    gui.measurement_thread = None
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui._update_live_plots = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None

    gui._handle_cutoff_event()
    joined = "\n".join(gui.logs)
    assert "Heater is OFF" not in joined, f"False 'Heater is OFF' logged!\n{joined}"
    assert "CRITICAL" in joined and "NOT CONFIRMED" in joined
    last_title = gui.ax_main.set_title.call_args[0][0]
    assert "NOT CONFIRMED" in last_title


# ===========================================================================
# OPUS PASS-3 RE-VERIFICATION (R3):
# RT L340 real worker + _process_data_queue() with RDGST?=32 and RANGE 0
# failing must NEVER raise AttributeError on backend.lakeshore.control_input
# after close_instruments() sets lakeshore=None; queue must reach CUTOFF /
# RuntimeError and report CRITICAL unconfirmed. Also locked CSV in Excel must
# NEVER prevent COMPLETE / CUTOFF from turning heater off in RT L340 & L350.
# ===========================================================================

@pytest.mark.parametrize("scenario", ["cutoff_400k", "invalid_10_at_305k"])
def test_r3_rt_l340_real_worker_and_queue_with_rdgst32_and_failing_range0(
    scenario, monkeypatch, tmp_path
):
    """Exact reproduction of Opus Pass-3 R3: real worker -> close_instruments()
    sets lakeshore=None -> _process_data_queue() reads queued RDGST?=32 tuple
    followed by CUTOFF / RuntimeError."""
    mod = _load("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)

    class _DeadRangeLS(mod.Lakeshore340_Backend):
        def __init__(self):
            self.control_input = "A"
            self.instrument = MagicMock()
            self.instrument.write.side_effect = OSError("RANGE 0 bus dead")

        def set_heater_range(self, *a):
            pass

        def start_ramp(self, *a, **k):
            pass

        def get_temperature(self, *a):
            return 400.0 if scenario == "cutoff_400k" else 305.0

        def get_reading_status(self, *a):
            return 32  # temp overrange -> triggers _log_measurement_data RDGST branch!

        def get_heater_output(self):
            return 50.0

        def get_heater_status(self):
            return 0, "No error"

    be = mod.Combined_Backend()
    be.lakeshore = _DeadRangeLS()
    be.keithley = FakeK6517B()
    be.params = {
        "start_temp": 300.0,
        "end_temp": 310.0,
        "rate": 5.0,
        "cutoff": 320.0,
        "source_voltage": 10.0,
        "delay": 0.0,
        "input": "A",
    }

    class _FastWaitEvent(threading.Event):
        def wait(self, timeout=None):
            return self.is_set()

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.root = MagicMock()
    gui.backend = be
    gui.is_stabilizing = False
    gui.is_running = True
    gui.last_htr_error = 0
    gui.current_heater_range = "high"
    gui.start_time = time.time() - 1.0
    gui.data_filepath = str(tmp_path / f"rt_r3_{scenario}.dat")
    with open(gui.data_filepath, "w", newline="") as f:
        f.write("header\n")
    gui.data_storage = {"time": [], "temperature": [], "current": [], "resistance": []}
    gui.data_queue = queue.Queue()
    gui.stop_event = _FastWaitEvent()
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui._update_live_plots = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None

    # Run real worker to completion: sets be.lakeshore = None BEFORE GUI drains queue!
    worker = threading.Thread(
        target=gui._measurement_worker, args=(gui.data_queue,), daemon=True
    )
    gui.measurement_thread = worker
    worker.start()
    worker.join(timeout=5.0)
    assert not worker.is_alive(), "Worker thread hung!"
    assert be.lakeshore is None, "Worker should have closed and cleared lakeshore"

    # Now run _process_data_queue(): MUST NOT raise AttributeError on None.control_input!
    gui._process_data_queue()

    assert gui.is_running is False, "GUI stayed stuck in is_running=True!"
    joined = "\n".join(gui.logs)
    assert "ERROR processing measurement point" not in joined, (
        f"Unexpected error while logging RDGST? after lakeshore=None!\nLogs:\n{joined}"
    )
    assert "Heater is OFF" not in joined, f"False 'Heater is OFF' logged!\n{joined}"
    assert "CRITICAL" in joined and "NOT CONFIRMED" in joined, (
        f"Missing CRITICAL unconfirmed warning!\nLogs:\n{joined}"
    )
    last_title = gui.ax_main.set_title.call_args[0][0]
    assert "NOT CONFIRMED" in last_title


@pytest.mark.parametrize(
    "rel_path,is_l340",
    [
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L340_T_Control_GUI.py", True),
        ("pica/keithley/k6517b/High_Resistance/RT_K6517B_L350_T_Control_GUI.py", False),
    ],
)
def test_r3_rt_control_locked_csv_never_blocks_complete_shutdown(
    rel_path, is_l340, monkeypatch
):
    """If CSV is locked (e.g. open in Excel), _process_data_queue must still process
    COMPLETE and shut down the heater instead of aborting the queue loop."""
    mod = _load(rel_path)

    gui = object.__new__(mod.Integrated_RT_GUI)
    gui.root = MagicMock()
    gui.is_stabilizing = False
    gui.is_running = True
    gui.current_heater_range = "high"
    gui.measurement_thread = None
    gui.stop_event = threading.Event()
    gui.data_queue = queue.Queue()
    gui.data_filepath = "locked_rt_excel.dat"
    gui.data_storage = {"time": [], "temperature": [], "current": [], "resistance": []}
    gui.start_button = MagicMock()
    gui.stop_button = MagicMock()
    gui.ax_main = MagicMock()
    gui.canvas = MagicMock()
    gui._update_live_plots = MagicMock()
    gui.logs = []
    gui.log = gui.logs.append
    gui._beep = lambda: None

    closed = []

    class _Be:
        lakeshore = None
        params = {"source_voltage": 10.0, "input": "A"}

        def close_instruments(self):
            closed.append(True)
            return []

    gui.backend = _Be()
    if not is_l340:
        monkeypatch.setattr(mod.messagebox, "showinfo", lambda *a, **k: None)

    real_open = builtins.open

    def _locked_open(path, *a, **k):
        if "locked_rt_excel.dat" in str(path):
            raise PermissionError("CSV locked by Excel")
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", _locked_open)

    if is_l340:
        gui.data_queue.put((310.0, 40.0, 1e-9, 1e10, 5.0, 0))
    else:
        gui.data_queue.put((310.0, 40.0, 1e-9, 1e10, 5.0))
    gui.data_queue.put("COMPLETE")

    gui._process_data_queue()

    assert gui.is_running is False, "Locked CSV prevented COMPLETE from stopping run!"
    assert closed == [True], "Locked CSV prevented heater shutdown on COMPLETE!"
    assert any("ERROR processing measurement point" in m for m in gui.logs)


