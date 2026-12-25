"""Tests for the Keithley 197A monitor (GUI and headless editions).

The 197A is pre-SCPI: it has no identify query, so a mis-set address cannot
be caught the usual way. Any address can be changed on the rack, so "wrong
instrument at this address" is a realistic failure, not a theoretical one. These tests pin down the guard that
catches it before any 197-dialect command is written, and pin the command
table itself so a function the meter does not have cannot creep back in.

Runnable as plain Python as well as under pytest.
"""

import ast
import importlib.util
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

GUI_PATH = os.path.join(REPO_ROOT, "pica", "keithley", "k197a",
                        "Monitor_K197A_GUI.py")
CLI_PATH = os.path.join(REPO_ROOT, "pica", "keithley", "k197a",
                        "Instrument_Control",
                        "Monitor_K197A_Instrument_Control.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gui = _load("k197a_gui_under_test", GUI_PATH)
cli = _load("k197a_cli_under_test", CLI_PATH)
EDITIONS = (("GUI", gui), ("CLI", cli))

GUI_SOURCE = open(GUI_PATH, encoding="utf-8").read()
CLI_SOURCE = open(CLI_PATH, encoding="utf-8").read()


class FakeMeter:
    """Records writes; replies with a canned string or raises."""

    def __init__(self, reply="NDCV+1.23456E+0", raise_on_read=None):
        self.reply = reply
        self.raise_on_read = raise_on_read
        self.writes = []
        self.reads = 0
        self.closed = False
        self.read_termination = None
        self.write_termination = None
        self.timeout = None

    def write(self, command):
        self.writes.append(command)

    def read(self):
        self.reads += 1
        if self.raise_on_read is not None:
            raise self.raise_on_read
        return self.reply

    def close(self):
        self.closed = True


class _PatchVisa:
    def __init__(self, module, meter):
        self.module = module
        self.meter = meter

    def __enter__(self):
        self._old = self.module.pyvisa
        meter = self.meter

        class _FakeRM:
            def open_resource(self, address):
                return meter

        class _FakeVisa:
            ResourceManager = staticmethod(_FakeRM)
            errors = self._old.errors if self._old else None

        self.module.pyvisa = _FakeVisa
        return meter

    def __exit__(self, *exc):
        self.module.pyvisa = self._old
        return False


def _backend(module, meter):
    with _PatchVisa(module, meter):
        return module.Keithley197A_Backend("GPIB0::7::INSTR")


# ------------------------------------------------------- the command table

def test_the_197a_has_no_four_wire_ohms_function():
    """The 197A is a 2-wire meter: there are no sense terminals to use."""
    for label, module in EDITIONS:
        assert "4-wire ohms" not in module.CMD["function"], label
        assert "4-wire ohms" not in module.FUNCTION_UNITS, label
        assert "4-wire ohms" not in module.FUNCTION_NAMES, label


def test_no_function_code_beyond_the_documented_range():
    for label, module in EDITIONS:
        for name, code in module.CMD["function"].items():
            assert code[0] == "F", (label, name, code)
            assert code[1:].isdigit(), (label, name, code)
            assert 0 <= int(code[1:]) <= 5, (label, name, code)


def test_range_codes_are_r0_through_r7_with_r0_as_autorange():
    for label, module in EDITIONS:
        assert module.CMD["range"]["auto"] == "R0", label
        for n in range(1, 8):
            assert module.CMD["range"][str(n)] == f"R{n}", label
        assert len(module.CMD["range"]) == 8, label


def test_function_codes_are_unique():
    for label, module in EDITIONS:
        codes = list(module.CMD["function"].values())
        assert len(codes) == len(set(codes)), (label, codes)


def test_every_function_has_a_unit_and_appears_in_the_dropdown():
    for label, module in EDITIONS:
        for name in module.CMD["function"]:
            assert name in module.FUNCTION_UNITS, (label, name)
            assert name in module.FUNCTION_NAMES, (label, name)
        assert set(module.FUNCTION_NAMES) == set(module.CMD["function"]), label


def test_only_ohm_functions_are_labelled_ohm():
    """A unit label that does not match the function is how data goes wrong."""
    for label, module in EDITIONS:
        for name, unit in module.FUNCTION_UNITS.items():
            if unit == "Ohm":
                assert "ohms" in name, (label, name)


def test_the_two_editions_ship_the_same_command_table():
    assert gui.CMD == cli.CMD
    assert gui.FUNCTION_UNITS == cli.FUNCTION_UNITS
    assert gui.FUNCTION_NAMES == cli.FUNCTION_NAMES
    assert gui.RANGE_NAMES == cli.RANGE_NAMES


def test_no_scpi_colon_command_anywhere_in_either_edition():
    """This interface predates SCPI; a colon command would be nonsense."""
    for label, source in (("GUI", GUI_SOURCE), ("CLI", CLI_SOURCE)):
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            if getattr(node.func, "attr", "") not in ("write", "query"):
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    assert not arg.value.startswith(":"), (label, arg.value)
                    assert "*IDN" not in arg.value, (label, arg.value)
                    assert "*RST" not in arg.value, (label, arg.value)


# ------------------------------------------------------------- configure

def test_configure_concatenates_function_range_and_one_execute():
    for label, module in EDITIONS:
        meter = FakeMeter()
        backend = _backend(module, meter)
        command = backend.configure("DC volts", "auto")
        assert command == "F0R0X", label
        assert meter.writes == ["F0R0X"], label


def test_configure_ends_in_exactly_one_execute_character():
    for label, module in EDITIONS:
        meter = FakeMeter()
        backend = _backend(module, meter)
        for name in module.FUNCTION_NAMES:
            for range_name in module.RANGE_NAMES:
                command = backend.configure(name, range_name)
                assert command.endswith("X"), (label, command)
                assert command.count("X") == 1, (label, command)


def test_configure_rejects_a_function_the_meter_does_not_have():
    meter = FakeMeter()
    backend = _backend(gui, meter)
    try:
        backend.configure("4-wire ohms", "auto")
    except KeyError:
        pass
    else:
        raise AssertionError("a 4-wire function was accepted")
    assert meter.writes == []


# ------------------------------------------------- the wrong-instrument guard

def test_a_scpi_identity_reply_is_refused_as_the_wrong_instrument():
    """A Keithley 2182 sitting on the 197A's address must be caught."""
    for label, module in EDITIONS:
        meter = FakeMeter(
            reply="KEITHLEY INSTRUMENTS INC.,MODEL 2182,4321,C02")
        backend = _backend(module, meter)
        try:
            backend.probe()
        except module.WrongInstrumentError as exc:
            assert "2182" in str(exc), label
        else:
            raise AssertionError(f"{label}: a 2182 was accepted as a 197A")


def test_a_meter_style_reply_is_accepted():
    for label, module in EDITIONS:
        for reply in ("NDCV+1.23456E+0", "+1.23456E+0", "1.2345",
                      "-0.0001", "NOHM+9.9999E+9"):
            meter = FakeMeter(reply=reply)
            backend = _backend(module, meter)
            assert backend.probe() == reply, (label, reply)


def test_a_reply_with_no_number_at_all_is_refused():
    for label, module in EDITIONS:
        meter = FakeMeter(reply="OVERFLOW")
        backend = _backend(module, meter)
        try:
            backend.probe()
        except module.WrongInstrumentError:
            pass
        else:
            raise AssertionError(f"{label}: a non-numeric reply was accepted")


def test_the_probe_sends_only_the_bare_execute_character():
    for label, module in EDITIONS:
        meter = FakeMeter()
        backend = _backend(module, meter)
        backend.probe()
        assert meter.writes == ["X"], (label, meter.writes)


def test_a_silent_address_raises_no_response_not_wrong_instrument():
    import pyvisa
    for label, module in EDITIONS:
        meter = FakeMeter(raise_on_read=pyvisa.errors.VisaIOError(-1073807339))
        backend = _backend(module, meter)
        try:
            backend.probe()
        except module.NoResponseError as exc:
            assert "1973A" in str(exc), label
        else:
            raise AssertionError(f"{label}: a bus timeout was misreported")


def test_looks_like_reading_separates_readings_from_identity_strings():
    for label, module in EDITIONS:
        assert module.looks_like_reading("NDCV+1.23456E+0"), label
        assert module.looks_like_reading("0"), label
        assert not module.looks_like_reading(
            "KEITHLEY INSTRUMENTS INC.,MODEL 2182,4321,C02"), label
        assert not module.looks_like_reading("Cryocon,34,204683,3.18A"), label
        assert not module.looks_like_reading(""), label
        assert not module.looks_like_reading("no numbers here"), label


def test_probe_runs_before_configure_in_both_entry_points():
    """The guard is worthless if a command goes out before it runs."""
    for label, source in (("GUI", GUI_SOURCE), ("CLI", CLI_SOURCE)):
        probe_at = source.index(".probe()")
        configure_at = source.index(".configure(function_name")
        assert probe_at < configure_at, label


def test_both_entry_points_handle_the_wrong_instrument_error_explicitly():
    for label, source in (("GUI", GUI_SOURCE), ("CLI", CLI_SOURCE)):
        assert "except WrongInstrumentError" in source, label


# --------------------------------------------------------- reading parsing

def test_parse_reading_pulls_the_number_out_of_a_prefixed_reply():
    for label, module in EDITIONS:
        value, raw = module.parse_reading("NDCV+1.23456E+0")
        assert value == 1.23456, label
        assert raw == "NDCV+1.23456E+0", label


def test_parse_reading_returns_none_rather_than_raising():
    for label, module in EDITIONS:
        assert module.parse_reading(None) == (None, ""), label
        assert module.parse_reading("OVERFLOW")[0] is None, label
        assert module.parse_reading("")[0] is None, label


def test_parse_reading_keeps_the_sign():
    for label, module in EDITIONS:
        assert module.parse_reading("-1.5")[0] == -1.5, label
        assert module.parse_reading("NDCV-9.9999E+9")[0] == -9.9999e9, label


# ------------------------------------------------------------ poll rate

def test_the_poll_interval_is_clamped_to_the_meters_own_reading_rate():
    """The 197A answers at most 3 readings per second; faster returns stale."""
    for label, module in EDITIONS:
        assert abs(module.MIN_POLL_INTERVAL - 1 / 3) < 0.01, label
        assert module.DEFAULT_POLL_INTERVAL >= module.MIN_POLL_INTERVAL, label


def test_clamp_interval_raises_a_too_fast_request():
    assert cli.clamp_interval(0.01) == cli.MIN_POLL_INTERVAL
    assert cli.clamp_interval(2.0) == 2.0


# ------------------------------------------------------------- shutdown

def test_close_releases_the_session_without_writing():
    for label, module in EDITIONS:
        meter = FakeMeter()
        backend = _backend(module, meter)
        meter.writes.clear()
        backend.close()
        assert meter.writes == [], label
        assert meter.closed is True, label
        assert backend.instrument is None, label


# ----------------------------------------- GUI close-time VISA race guards

def _make_headless_gui(tmp_path=None):
    """Build a lightweight K197AMonitorGUI instance without creating a Tk root."""
    import queue as _queue
    import tempfile
    import threading

    app = gui.K197AMonitorGUI.__new__(gui.K197AMonitorGUI)
    app.is_running = False
    app._stopping = False
    app._closing = False
    app._stop_event = threading.Event()
    app.measurement_thread = None
    app._queue_after_id = None
    app._plot_flush_id = None
    app._close_after_id = None
    app._close_deadline = 0.0
    app._CLOSE_WAIT_SECONDS = 2.0
    app.start_time = 0.0
    app.backend = None
    app.poll_interval = 60.0
    app.active_unit = "V"
    app.data_storage = {'time': [], 'reading': []}
    app.data_queue = _queue.Queue()
    app._redraw_interval = 0.25
    app._last_plot_draw = 0.0
    app._plot_dirty = False
    app.logs = []
    app.log = app.logs.append

    if tmp_path is None:
        fd, path = tempfile.mkstemp(suffix="_k197a_test.dat")
        os.close(fd)
        app.data_filepath = path
    else:
        app.data_filepath = str(tmp_path)

    class _FakeButton:
        def __init__(self):
            self.state = 'normal'

        def config(self, **kwargs):
            if 'state' in kwargs:
                self.state = kwargs['state']

    class _FakeVar:
        def __init__(self):
            self.value = None

        def set(self, v):
            self.value = v

    class _FakeRoot:
        def __init__(self):
            self.destroyed = False
            self.scheduled = []
            self.cancelled = []
            self._next_id = 1

        def after(self, delay, callback):
            aid = f"after-{self._next_id}"
            self._next_id += 1
            self.scheduled.append((aid, delay, callback))
            return aid

        def after_cancel(self, aid):
            self.cancelled.append(aid)

        def destroy(self):
            self.destroyed = True

    app.start_button = _FakeButton()
    app.stop_button = _FakeButton()
    app.reading_label_var = _FakeVar()
    app.root = _FakeRoot()
    app._refresh_plot = lambda force=False: None
    return app


def test_gui_on_closing_waits_for_live_worker_before_closing_visa_and_drains_final_row():
    """Closing while read_raw() is in flight must never close VISA concurrently
    and must persist the final queued reading before destroying the window."""
    import threading
    import time

    app = _make_headless_gui()
    in_read = threading.Event()
    release_read = threading.Event()
    events = []

    class _BlockingBackend:
        def read_raw(self):
            events.append("read_start")
            in_read.set()
            release_read.wait(timeout=5.0)
            events.append("read_end")
            return "NDCV+2.50000E+0"

        def close(self):
            events.append("close")

    app.backend = _BlockingBackend()
    app.is_running = True
    app.start_time = time.time()
    app.measurement_thread = threading.Thread(
        target=app._measurement_worker, args=(app.backend,), daemon=True)
    app.measurement_thread.start()

    orig_ask = gui.messagebox.askyesno
    gui.messagebox.askyesno = lambda *a, **kw: True
    try:
        assert in_read.wait(timeout=2.0), "worker never entered read_raw()"
        app._on_closing()
        # While worker is still inside read_raw(), neither close() nor destroy() runs.
        assert "close" not in events, f"backend.close() raced live read_raw(): {events}"
        assert app.root.destroyed is False
        assert app._close_after_id is not None

        # A second close click while already closing must be a no-op.
        scheduled_before = len(app.root.scheduled)
        app._on_closing()
        assert len(app.root.scheduled) == scheduled_before

        # Release the in-flight read and let the worker exit cleanly.
        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        assert not app.measurement_thread.is_alive()

        # Run the scheduled close poll callback.
        app._poll_close_ready()
        assert events == ["read_start", "read_end", "close"], events
        assert app.backend is None
        assert app.root.destroyed is True

        # Final reading must have been drained and written to disk.
        with open(app.data_filepath, encoding="utf-8") as fh:
            content = fh.read()
        assert "2.500000e+00" in content, f"final row lost on close: {content!r}"
    finally:
        gui.messagebox.askyesno = orig_ask
        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_on_closing_after_stop_waits_for_winding_down_worker():
    """Even when is_running is already False after Stop, clicking X must wait
    for a still-alive worker rather than closing VISA underneath it."""
    import threading
    import time

    app = _make_headless_gui()
    in_read = threading.Event()
    release_read = threading.Event()
    events = []

    class _BlockingBackend:
        def read_raw(self):
            in_read.set()
            release_read.wait(timeout=5.0)
            events.append("read_end")
            return "NDCV+3.00000E+0"

        def close(self):
            events.append("close")

    app.backend = _BlockingBackend()
    app.is_running = True
    app.start_time = time.time()
    app.measurement_thread = threading.Thread(
        target=app._measurement_worker, args=(app.backend,), daemon=True)
    app.measurement_thread.start()

    try:
        assert in_read.wait(timeout=2.0)
        app.stop_measurement()
        assert app.is_running is False
        assert app._stopping is True
        assert app.start_button.state == 'disabled'

        # Close now without a Yes/No prompt since is_running is False.
        app._on_closing()
        assert "close" not in events
        assert app.root.destroyed is False
        # Must not duplicate "Logging stopped by user."
        assert app.logs.count("Logging stopped by user.") == 1

        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        app._poll_close_ready()
        assert events == ["read_end", "close"], events
        assert app.root.destroyed is True
    finally:
        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_on_closing_with_stuck_worker_skips_concurrent_visa_close():
    """If the worker stays hung past the close deadline, the window closes
    without calling backend.close() concurrently on the live VISA handle."""
    import threading
    import time

    app = _make_headless_gui()
    app._CLOSE_WAIT_SECONDS = 0.05
    in_read = threading.Event()
    release_read = threading.Event()
    closed = []

    class _HungBackend:
        def read_raw(self):
            in_read.set()
            release_read.wait(timeout=5.0)
            return "NDCV+1.0E+0"

        def close(self):
            closed.append(True)

    app.backend = _HungBackend()
    app.is_running = True
    app.start_time = time.time()
    app.measurement_thread = threading.Thread(
        target=app._measurement_worker, args=(app.backend,), daemon=True)
    app.measurement_thread.start()

    orig_ask = gui.messagebox.askyesno
    gui.messagebox.askyesno = lambda *a, **kw: True
    try:
        assert in_read.wait(timeout=2.0)
        app._on_closing()
        time.sleep(0.08)
        app._poll_close_ready()
        assert closed == [], "backend.close() must not run while worker is stuck"
        assert app.root.destroyed is True
        assert any("did not finish in time" in m for m in app.logs)
    finally:
        gui.messagebox.askyesno = orig_ask
        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_stop_interrupts_long_poll_sleep():
    """stop_measurement() must wake a long poll sleep immediately via Event.wait."""
    import threading
    import time

    app = _make_headless_gui()
    app.poll_interval = 60.0
    read_done = threading.Event()

    class _FastBackend:
        def read_raw(self):
            read_done.set()
            return "NDCV+1.0E+0"

        def close(self):
            pass

    app.backend = _FastBackend()
    app.is_running = True
    app.start_time = time.time()
    app.measurement_thread = threading.Thread(
        target=app._measurement_worker, args=(app.backend,), daemon=True)
    app.measurement_thread.start()

    try:
        assert read_done.wait(timeout=2.0)
        t0 = time.monotonic()
        app.stop_measurement()
        app.measurement_thread.join(timeout=2.0)
        elapsed = time.monotonic() - t0
        assert not app.measurement_thread.is_alive()
        assert elapsed < 1.0, f"stop took {elapsed:.2f}s (sleep not interruptible)"
    finally:
        app._stop_event.set()
        app.measurement_thread.join(timeout=2.0)
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_blocks_start_and_connect_while_stopping_then_recovers_on_queue_tick():
    """After stop_measurement() sets is_running=False while read_raw() is still
    in flight, _worker_alive() must block connect/start without closing the
    backend, and _process_data_queue() must re-enable Start once the worker exits."""
    import threading
    import time

    app = _make_headless_gui()
    in_read = threading.Event()
    release_read = threading.Event()
    closed = []

    class _BlockingBackend:
        def read_raw(self):
            in_read.set()
            release_read.wait(timeout=5.0)
            return "NDCV+4.25000E+0"

        def close(self):
            closed.append(True)

    orig_backend = _BlockingBackend()
    app.backend = orig_backend
    app.is_running = True
    app.start_time = time.time()
    app.entries = {"Address": type("E", (), {"get": lambda self: "GPIB0::7::INSTR"})()}
    app.measurement_thread = threading.Thread(
        target=app._measurement_worker, args=(app.backend,), daemon=True)
    app.measurement_thread.start()

    try:
        assert in_read.wait(timeout=2.0)
        app.stop_measurement()
        assert app.is_running is False
        assert app._worker_alive() is True
        assert app._stopping is True
        assert app.start_button.state == 'disabled'

        # With is_running=False and worker still alive, _worker_alive() must
        # block both reconnect and restart while leaving backend untouched.
        assert app.connect_instrument() is False
        assert app.backend is orig_backend
        assert closed == []
        assert any("Cannot reconnect" in m for m in app.logs)

        app.start_measurement()
        assert app.is_running is False
        assert any("still finishing" in m for m in app.logs)

        # Release the in-flight read and drive the scheduled queue tick.
        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        assert not app._worker_alive()

        app._process_data_queue()
        assert app._stopping is False
        assert app.start_button.state == 'normal'
        assert app.stop_button.state == 'disabled'

        with open(app.data_filepath, encoding="utf-8") as fh:
            content = fh.read()
        assert "4.250000e+00" in content, f"final row lost after Stop: {content!r}"
    finally:
        release_read.set()
        app.measurement_thread.join(timeout=2.0)
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_worker_error_saves_prior_row_stops_run_and_recovers():
    """When read_raw() raises mid-run after a good reading, the earlier row is
    saved, the run stops cleanly without duplicate timers, and Start recovers."""
    import threading
    import time

    app = _make_headless_gui()
    app.poll_interval = 0.0
    second_call_started = threading.Event()
    allow_error_exit = threading.Event()
    calls = {"n": 0}

    class _FailingBackend:
        def read_raw(self):
            calls["n"] += 1
            if calls["n"] == 1:
                return "NDCV+1.25000E+0"
            second_call_started.set()
            raise RuntimeError("GPIB read timeout")

        def close(self):
            pass

    app.backend = _FailingBackend()
    app.is_running = True
    app.start_button.config(state='disabled')
    app.stop_button.config(state='normal')
    app.start_time = time.time()

    # Keep the worker alive momentarily after enqueuing the exception so we
    # also exercise the single-timer guard when stop_measurement() runs while
    # _worker_alive() is still True.
    def _worker_wrapper():
        app._measurement_worker(app.backend)
        allow_error_exit.wait(timeout=2.0)

    app.measurement_thread = threading.Thread(target=_worker_wrapper, daemon=True)
    app.measurement_thread.start()

    try:
        assert second_call_started.wait(timeout=2.0)
        # Wait until both the good reading and the exception are queued.
        deadline = time.monotonic() + 2.0
        while app.data_queue.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert app.data_queue.qsize() >= 2

        scheduled_before = len(app.root.scheduled)
        app._process_data_queue()
        # Only one timer chain must be scheduled on this tick.
        assert len(app.root.scheduled) - scheduled_before == 1
        assert app.is_running is False
        assert any("RUNTIME ERROR in worker thread" in m for m in app.logs)

        allow_error_exit.set()
        app.measurement_thread.join(timeout=2.0)
        assert not app._worker_alive()

        app._process_data_queue()
        assert app._stopping is False
        assert app.start_button.state == 'normal'
        assert app.stop_button.state == 'disabled'

        with open(app.data_filepath, encoding="utf-8") as fh:
            content = fh.read()
        assert "1.250000e+00" in content, f"good row lost on worker error: {content!r}"
    finally:
        allow_error_exit.set()
        app._stop_event.set()
        app.measurement_thread.join(timeout=2.0)
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_startup_failure_restores_start_button():
    """If startup raises after Start/Stop buttons flip (e.g., Thread.start fails),
    Start must be re-enabled so the GUI is not locked."""
    import tempfile

    app = _make_headless_gui()
    tmp_dir = tempfile.mkdtemp(prefix="pica_k197a_start_fail_")
    app.file_location_path = tmp_dir
    app.entries = {
        "Sample Name": type("E", (), {"get": lambda self: "TestSample"})(),
        "Address": type("E", (), {"get": lambda self: "GPIB0::7::INSTR"})(),
        "Poll Interval (s)": type("E", (), {"get": lambda self: "1.0"})(),
    }
    app.function_cb = type("CB", (), {"get": lambda self: "DC Volts"})()
    app.range_cb = type("CB", (), {"get": lambda self: "Auto"})()
    app.backend = type("B", (), {"configure": lambda self, f, r: "F0R0X"})()
    app.line_main = type("L", (), {"set_data": lambda self, x, y: None})()
    app.ax_main = type("A", (), {
        "set_title": lambda self, *a, **kw: None,
        "set_ylabel": lambda self, *a, **kw: None,
    })()
    app.canvas = type("C", (), {"draw_idle": lambda self: None})()

    errors_shown = []
    orig_showerror = gui.messagebox.showerror
    orig_thread = gui.threading.Thread

    class _BoomThread:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            raise RuntimeError("cannot start thread")

        def is_alive(self):
            return False

    gui.messagebox.showerror = lambda *a, **kw: errors_shown.append(a)
    gui.threading.Thread = _BoomThread
    try:
        app.start_measurement()
        assert app.is_running is False
        assert app._stopping is False
        assert app.start_button.state == 'normal'
        assert app.stop_button.state == 'disabled'
        assert len(errors_shown) == 1
    finally:
        gui.messagebox.showerror = orig_showerror
        gui.threading.Thread = orig_thread
        if app.data_filepath and os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)
        if os.path.isdir(tmp_dir):
            os.rmdir(tmp_dir)


def test_gui_finalize_close_still_closes_visa_and_destroys_on_drain_error():
    """An unexpected exception while draining or finishing during close must
    not leave the window unclosable or leak the VISA handle."""
    app = _make_headless_gui()
    closed = []

    class _IdleBackend:
        def close(self):
            closed.append(True)

    app.backend = _IdleBackend()
    app._drain_data_queue = lambda: (_ for _ in ()).throw(RuntimeError("unexpected drain boom"))
    try:
        app._on_closing()
        assert closed == [True]
        assert app.backend is None
        assert app.root.destroyed is True
        assert any("ERROR draining queue during close" in m for m in app.logs)
    finally:
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


def test_gui_on_closing_when_idle_closes_immediately_and_aborts_on_no():
    """Idle close releases VISA right away; answering No when running aborts close;
    a re-entrant close during askyesno does not finalize twice."""
    app = _make_headless_gui()
    closed = []

    class _IdleBackend:
        def close(self):
            closed.append(True)

    app.backend = _IdleBackend()
    app.is_running = True
    orig_ask = gui.messagebox.askyesno
    gui.messagebox.askyesno = lambda *a, **kw: False
    try:
        app._on_closing()
        assert closed == []
        assert app.root.destroyed is False
        assert app._closing is False

        # Re-entrant close while modal askyesno is open must only finalize once.
        destroy_count = {"n": 0}
        orig_destroy = app.root.destroy

        def _counting_destroy():
            destroy_count["n"] += 1
            orig_destroy()

        app.root.destroy = _counting_destroy

        def _nested_yes(*a, **kw):
            app._closing = True
            return True

        gui.messagebox.askyesno = _nested_yes
        app._on_closing()
        assert destroy_count["n"] == 0
        assert closed == []

        # Normal idle close destroys once and closes VISA once.
        app._closing = False
        app.is_running = False
        app._on_closing()
        assert closed == [True]
        assert destroy_count["n"] == 1
        assert app.backend is None
        assert app.root.destroyed is True
    finally:
        gui.messagebox.askyesno = orig_ask
        if os.path.exists(app.data_filepath):
            os.remove(app.data_filepath)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL  {name}: {exc}")
    print(f"\n{failures} failure(s)")
    sys.exit(1 if failures else 0)
