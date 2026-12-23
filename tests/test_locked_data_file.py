"""A data file that is open in Excel must not end a run or lose a row.

Covers the resistance programs, the three Temp Monitors and the E4980A T-scans
(LOCKED-FILE-1, 23 Dec 2026), and the readings still queued when Stop is pressed.
"""
import ast
import builtins
import importlib
import math
import queue
import re
from collections import deque
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
ROW_WRITERS = sorted(
    p.relative_to(ROOT).with_suffix("").as_posix().replace("/", ".")
    for p in (ROOT / "pica").rglob("*_GUI.py")
    if re.search(r"def (_write_row|_write_line)\(self, (cells|line)\)",
                 p.read_text(encoding="utf-8")) and "pfeiffer" not in p.as_posix())
E4980A = ["pica.keysight.Temprature_Scan_" + x + "E4980A_GUI" for x in
          ("", "L340_", "Passive_", "Passive_L340_", "Passive_CC34_")]
HEATED = E4980A[:2]


def gui_class(mod, method):
    return next(c for c in vars(mod).values()
                if isinstance(c, type) and method in vars(c))


def test_the_list_is_complete():
    assert len(ROW_WRITERS) == 25, ROW_WRITERS


@pytest.fixture(params=ROW_WRITERS)
def writer(request, tmp_path):
    mod = importlib.import_module(request.param)
    name = "_write_row" if hasattr(mod, "csv") and "_write_row(" in Path(
        mod.__file__).read_text(encoding="utf-8") else "_write_line"
    app = object.__new__(gui_class(mod, name))
    app.lines = []
    app.log = app.lines.append
    app.data_filepath = str(tmp_path / "run.csv")
    row = (lambda n: [str(n), "x"]) if name == "_write_row" else (lambda n: f"{n},x\n")
    app.put = lambda n: getattr(app, name)(row(n))
    app.rows = lambda path: [x[0] for x in Path(path).read_text(
        encoding="utf-8").split("\n") if x.strip()]
    return app


def lock(monkeypatch, path):
    real, state = builtins.open, {"on": True}

    def fake(name, *a, **k):
        if state["on"] and str(name) == path:
            raise PermissionError("open in Excel")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "open", fake)
    return state


def test_rows_wait_for_the_file_in_order(writer, monkeypatch):
    writer.put(1)
    state = lock(monkeypatch, writer.data_filepath)
    writer.put(2)
    writer.put(3)
    assert len(writer.lines) == 1                       # said once, not per row
    state["on"] = False
    writer.put(4)
    assert writer.rows(writer.data_filepath) == ["1", "2", "3", "4"]


def test_still_locked_at_stop_goes_to_a_rescue_file(writer, monkeypatch):
    lock(monkeypatch, writer.data_filepath)
    writer.put(1)
    writer.put(2)
    writer._rescue_pending_rows()
    rescued = list(Path(writer.data_filepath).parent.glob("run_RESCUED_*"))
    assert len(rescued) == 1 and writer.rows(rescued[0]) == ["1", "2"]
    assert not writer._pending_rows


def test_a_failed_disk_sync_does_not_write_a_row_twice(writer, monkeypatch):
    def no_sync(_fd):
        raise OSError("not supported on this share")
    monkeypatch.setattr("os.fsync", no_sync)
    writer.put(1)
    writer.put(2)
    assert writer.rows(writer.data_filepath) == ["1", "2"]


def scan(name):
    app = object.__new__(importlib.import_module(name).Integrated_CT_GUI)
    app.data_queue, app._pending_rows = queue.Queue(), deque()
    app._write_error_logged = False
    app.lines = []
    app.log = app.lines.append
    for attr in ("root", "stop_measurement", "_update_live_plots", "_alert_bell",
                 "_banner", "backend"):
        setattr(app, attr, MagicMock())
    return app


@pytest.mark.parametrize("name", HEATED)
def test_a_failing_file_never_hides_the_end_of_a_heated_scan(name):
    app = scan(name)
    app.is_running, app.is_stabilizing = True, False
    app._process_cycle = MagicMock(side_effect=PermissionError("open in Excel"))
    app.data_queue.put(("CYCLE", {}, 1.0))
    app.data_queue.put("COMPLETE")
    app._process_data_queue()
    assert app.stop_measurement.called                  # the heater-off path


@pytest.mark.parametrize("name", E4980A)
def test_the_sweep_cut_short_by_stop_is_saved_at_stop(name):
    app = scan(name)
    app._process_cycle, app._rescue_pending_rows = MagicMock(), MagicMock()
    app.data_queue.put(("CYCLE", {"points": [1]}, 2.0))
    app.data_queue.put("COMPLETE")
    app._drain_queue_at_stop()
    app._process_cycle.assert_called_once_with({"points": [1]}, 2.0)
    assert app.data_queue.empty() and not app.stop_measurement.called


@pytest.mark.parametrize("name", E4980A)
def test_one_locked_file_does_not_hold_back_the_others(name, tmp_path, monkeypatch):
    app = scan(name)
    locked, free = str(tmp_path / "1000Hz.txt"), str(tmp_path / "2000Hz.txt")
    state = lock(monkeypatch, locked)
    for n in range(3):
        app._flush_pending_rows()
        app._write_or_buffer(locked, f"{n}\n")
        app._write_or_buffer(free, f"{n}\n")
    assert Path(free).read_text(encoding="utf-8") == "0\n1\n2\n"
    assert not any("recovered" in x for x in app.lines)
    state["on"] = False
    app._flush_pending_rows()
    assert Path(locked).read_text(encoding="utf-8") == "0\n1\n2\n"
    assert any("recovered" in x for x in app.lines) and not app._pending_rows


@pytest.mark.parametrize("name", E4980A)
def test_a_file_still_locked_at_stop_is_rescued(name, tmp_path, monkeypatch):
    app = scan(name)
    path = str(tmp_path / "1000Hz.txt")
    lock(monkeypatch, path)
    app._write_or_buffer(path, "1\n")
    app._write_or_buffer(path, "2\n")
    app._drain_queue_at_stop()
    app._rescue_pending_rows()
    rescued = list(tmp_path.glob("1000Hz_RESCUED_*"))
    assert len(rescued) == 1 and rescued[0].read_text(encoding="utf-8") == "1\n2\n"


@pytest.mark.parametrize("name", [
    "pica.cryocon.T_Sensing_CC34_GUI", "pica.lakeshore.T_Sensing_L350_GUI",
    "pica.lakeshore.T_Sensing_L340_GUI"])
def test_closing_the_window_saves_before_it_goes(name, monkeypatch):
    mod = importlib.import_module(name)
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    app, calls = object.__new__(mod.TempMonitorGUI), MagicMock()
    app.is_running, app.measurement_thread, app.root = True, None, calls.root
    app.stop_measurement = calls.stop
    app._process_data_queue, app._rescue_pending_rows = calls.queue, calls.rescue
    app._on_closing()
    assert [x[0] for x in calls.mock_calls] == ["stop", "queue", "rescue", "root.destroy"]


def test_temp_monitor_never_logs_celsius_as_kelvin():
    """The link is back but the channel shows C: no value until it is K."""
    mod = importlib.import_module("pica.cryocon.T_Sensing_CC34_GUI")
    app = object.__new__(mod.TempMonitorGUI)
    app.data_queue, app.is_running, app._delay_s = queue.Queue(), True, 0
    app.start_time, app._start_monotonic = 0.0, None
    units = ["C", "C", "K"]
    reads = iter([300.0, IOError("cable"), 299.0])

    def read():
        value = next(reads, None)
        if value is None:
            app.is_running = False
            return 298.0
        if isinstance(value, Exception):
            raise value
        return value

    def configure():
        if units.pop(0) != "K":
            raise ValueError("reporting in 'C', not Kelvin")
    app.backend = MagicMock(read_temperature_tolerant=read,
                            configure_for_monitoring=configure)
    app._stop_event = MagicMock(wait=lambda _s: False)
    app._measurement_worker()
    assert units == []
    items = list(app.data_queue.queue)
    good = [i for i, x in enumerate(items) if isinstance(x, tuple)]
    back = next(i for i, x in enumerate(items) if "Reconnected" in str(x))
    assert [items[i][1] for i in good] == [300.0, 299.0, 298.0]
    assert good[0] < back < good[1]


@pytest.mark.parametrize("name", E4980A + [
    "pica.cryocon.T_Sensing_CC34_GUI", "pica.lakeshore.T_Sensing_L350_GUI",
    "pica.lakeshore.T_Sensing_L340_GUI"])
def test_every_start_uses_a_new_queue(name):
    """Rows of the run before must not reach the next run's file."""
    text = Path(importlib.import_module(name).__file__).read_text(encoding="utf-8")
    start = next(n for n in ast.walk(ast.parse(text))
                 if isinstance(n, ast.FunctionDef) and n.name == "start_measurement")
    assert "self.data_queue = queue.Queue()" in ast.get_source_segment(text, start)


@pytest.mark.parametrize("name", [
    "pica.keysight.Temprature_Scan_Passive_CC34_E4980A_GUI",
    "pica.novocontrol.Temprature_Scan_Passive_CC34_AlphaAN_GUI"])
def test_reconnect_goes_on_while_the_cryocon_shows_dashes(name, monkeypatch):
    mod = importlib.import_module(name)
    answers = {"*IDN?": "Cryocon Model 34, Rev 3.03A", "INPUT? A": "-------",
               "INPUT A:UNITS?": "K", "*OPC?": "1", "HEATER:OUTPWR?": "0"}
    link = MagicMock()
    link.query.side_effect = lambda command: answers[command]
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    visa = MagicMock()
    visa.ResourceManager.return_value.open_resource.return_value = link
    monkeypatch.setattr(mod, "pyvisa", visa)
    probe = mod.Cryocon34_Backend("GPIB0::23::INSTR")
    probe.channel = "A"
    with pytest.raises(mod.CryoconStatusError):
        probe.verify_channel()                          # at Start: refused
    assert math.isnan(probe.verify_channel(reconnecting=True))
