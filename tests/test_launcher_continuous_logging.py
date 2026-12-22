"""Tests for the launcher's continuous temperature / pressure logging
(long press on Reload) and the gauge dialog's COM3 default.

No Tk window and no instrument: the readers are module-level functions fed a
fake VISA resource manager, and the click / long-press logic is exercised on
a stand-in object. Runnable as plain Python as well as under pytest.
"""

import importlib.util
import os
import sys
import tempfile
from datetime import datetime, timedelta

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

V2_PATH = os.path.join(REPO_ROOT, "pica", "main_v2.py")
TPG_PATH = os.path.join(REPO_ROOT, "pica", "pfeiffer", "Pressure_Log_TPG361_GUI.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


v2 = _load("pica_main_v2_tplog", V2_PATH)


class _FakeInst:
    def __init__(self, replies, sent):
        self.replies, self.sent, self.timeout = replies, sent, None

    def query(self, cmd):
        self.sent.append(cmd)
        return self.replies[cmd]

    def close(self):
        pass


class _FakeRM:
    def __init__(self, replies):
        self.replies, self.sent, self.opened = replies, [], []

    def open_resource(self, res):
        self.opened.append(res)
        return _FakeInst(self.replies, self.sent)

    def close(self):
        pass


def _snap(**kw):
    s = {'time': datetime(2026, 11, 14, 10, 0, 30), 'temperature': None,
         'temp_units': None, 'temp_source': None, 'temp_note': None,
         'pressure': None, 'pressure_units': None, 'pressure_source': None,
         'pressure_error': None}
    s.update(kw)
    return s


# ------------------------------------------------------------ the readers

def test_lakeshore_is_read_with_the_same_query_as_the_scan():
    rm = _FakeRM({"KRDG? A": "+77.3000"})
    t, units, src, err = v2.read_temperature_snapshot(
        rm, {"Lakeshore 350": "GPIB0::12::INSTR", "Cryocon 34": "GPIB0::23::INSTR"})
    assert (t, units, err) == (77.3, 'K', None)
    assert "Lakeshore 350" in src
    assert rm.opened == ["GPIB0::12::INSTR"] and rm.sent == ["KRDG? A"]


def test_cryocon_reports_its_own_units():
    rm = _FakeRM({"INPUT? A": "295.10", "INPUT A:UNITS?": "K"})
    t, units, _src, err = v2.read_temperature_snapshot(
        rm, {"Cryocon 34": "GPIB0::23::INSTR"})
    assert (t, units, err) == (295.1, 'K', None)
    # Queries only -- the logger never configures anything.
    assert all(cmd.endswith("?") or "?" in cmd for cmd in rm.sent)


def test_no_controller_means_no_bus_traffic():
    rm = _FakeRM({})
    t, _u, _s, err = v2.read_temperature_snapshot(rm, {"Lakeshore 350": None})
    assert t is None and "no temperature controller" in err
    assert rm.opened == []


def test_temperature_is_skipped_when_asked_and_says_why():
    class _VisaStub:
        @staticmethod
        def ResourceManager():
            return _FakeRM({"KRDG? A": "10.0"})
    old_visa, old_avail = v2._visa, v2.PYVISA_AVAILABLE
    v2._visa, v2.PYVISA_AVAILABLE = (lambda: _VisaStub), True
    try:
        snap = v2.read_logging_snapshot(
            {"Lakeshore 350": "GPIB0::12::INSTR"}, None, read_temperature=False,
            temp_skip_reason="skipped: a measurement is running")
    finally:
        v2._visa, v2.PYVISA_AVAILABLE = old_visa, old_avail
    assert snap['temperature'] is None
    assert snap['temp_note'] == "skipped: a measurement is running"
    assert snap['pressure_error'] == "no gauge configured"


# --------------------------------------------------------------- the file

def test_a_row_writes_nan_for_a_missing_reading_and_stays_ascii():
    started = datetime(2026, 11, 14, 10, 0, 0)
    row = v2.tp_log_row(_snap(temp_note="skipped: a measurement is running",
                              pressure_error="Underrange"), started)
    assert row[1] == "30.0"
    assert row[2] == "NaN" and row[5] == "NaN"
    assert row[7] == "Underrange"
    row = v2.tp_log_row(_snap(temperature=4.2, temp_units='K',
                              temp_source="Lakeshore 350 · Input A",
                              pressure=1.5e-6, pressure_units="mbar"), started)
    assert row[2] == "4.2000" and row[5] == "1.5000E-06" and row[7] == "OK"
    for cell in row:
        cell.encode("ascii")            # cp1252 lab PCs: nothing exotic


def test_the_file_gets_a_header_and_every_row_lands():
    path = os.path.join(tempfile.mkdtemp(), "log.csv")
    started = datetime.now()
    assert v2.start_tp_log_file(path, 60, {"resource": "ASRL3::INSTR", "baud": 9600},
                                started)
    for i in range(3):
        snap = _snap(time=started + timedelta(seconds=60 * i), pressure=1e-3,
                     pressure_units="mbar")
        assert v2.append_tp_log_row(path, v2.tp_log_row(snap, started)) is None
    text = open(path, encoding="utf-8").read()
    text.encode("ascii")
    lines = text.strip().splitlines()
    assert lines[3] == ",".join(v2.TP_LOG_COLUMNS)
    assert len(lines) == 4 + 3
    assert "ASRL3::INSTR" in lines[2]


def test_a_write_failure_is_returned_not_raised():
    bad = os.path.join(tempfile.mkdtemp(), "no_such_dir", "log.csv")
    assert v2.append_tp_log_row(bad, ["x"])


# ------------------------------------------------- long press vs. click

class _Stub:
    def __init__(self, long_fired):
        self._reload_long_fired = long_fired
        self.scans = 0

    def start_scan(self):
        self.scans += 1


def test_a_short_click_still_scans():
    s = _Stub(False)
    v2.PICALauncherV2._on_reload_click(s)
    assert s.scans == 1


def test_the_release_after_a_long_press_does_not_scan():
    s = _Stub(True)
    v2.PICALauncherV2._on_reload_click(s)
    assert s.scans == 0
    # ...and the flag is spent, so the next ordinary click scans again.
    v2.PICALauncherV2._on_reload_click(s)
    assert s.scans == 1


def test_interval_wording():
    f = v2.PICALauncherV2._fmt_interval
    assert f(60.0) == "1 min" and f(300.0) == "5 min"
    assert f(90.0) == "90 s" and f(2.5) == "2.5 s"


def test_the_interval_has_a_floor():
    assert v2.TP_LOG_MIN_INTERVAL_S >= 1


# ------------------------------------------------------- COM3 default

def test_com3_is_the_default_in_both_places_but_not_auto_enabled():
    assert v2.GAUGE_DEFAULT_PORT == "COM3"
    assert v2.normalise_gauge_resource(v2.GAUGE_DEFAULT_PORT) == "ASRL3::INSTR"
    # Still opt-in: no file, no gauge.
    assert v2.load_pressure_gauge(os.path.join(tempfile.mkdtemp(), "x.json")) is None
    src = open(TPG_PATH, encoding="utf-8").read()
    assert 'DEFAULT_PORT = "COM3"' in src
    assert "self.port_cb.set(self.DEFAULT_PORT)" in src


def test_the_gauge_dialog_offers_usb_and_ethernet():
    src = open(V2_PATH, encoding="utf-8").read()
    dialog = src.split("def open_pressure_gauge_dialog", 1)[1].split("\n    def ", 1)[0]
    assert "USB cable" in dialog and "Ethernet" in dialog
    assert "Scan for USB / Serial Ports" in dialog
    assert "Find on LAN" in dialog
    assert "Test connection" in dialog
    assert "Open Pressure Logger" in dialog
    assert "optional" in dialog.lower()


# ----------------------------------------- multi-controller & deferred T/P

class _MultiRM:
    """Fake RM routing per-resource replies (values or Exceptions)."""

    def __init__(self, by_res):
        self.by_res = by_res
        self.opened = []
        self.sent = []
        self.closed = False

    def list_resources(self):
        return list(self.by_res.keys())

    def open_resource(self, res):
        self.opened.append(res)
        spec = self.by_res[res]
        if isinstance(spec, Exception):
            raise spec
        rm_sent = self.sent

        class _Inst:
            timeout = None

            def query(self, cmd):
                rm_sent.append((res, cmd))
                val = spec.get(cmd)
                if isinstance(val, Exception):
                    raise val
                if val is None:
                    raise TimeoutError(f"no reply to {cmd}")
                return val

            def close(self):
                pass

        return _Inst()

    def close(self):
        self.closed = True


def test_read_temperature_controllers_reads_both_lakeshore_350_and_340():
    rm = _MultiRM({
        "GPIB1::12::INSTR": {"KRDG? A": "300.12", "RDGST? A": "0"},
        "GPIB1::19::INSTR": {"KRDG? A": "298.45", "RDGST? A": "0"},
    })
    res = v2.read_temperature_controllers(rm, {
        "Lakeshore 350": "GPIB1::12::INSTR",
        "Lakeshore 340": "GPIB1::19::INSTR",
    })
    assert res["temperature"] == 300.12
    assert res["temp_units"] == "K"
    assert "Lakeshore 350" in res["temp_source"]
    assert "L340 298.4 K" in res["temp_source"] or "L340 298.5 K" in res["temp_source"]
    assert set(res["temperatures"]) == {"Lakeshore 350", "Lakeshore 340"}
    assert rm.opened == ["GPIB1::12::INSTR", "GPIB1::19::INSTR"]


def test_l350_fault_falls_back_to_l340_in_both_helpers():
    rm1 = _MultiRM({
        "GPIB1::12::INSTR": {"KRDG? A": "0.000", "RDGST? A": "16"},
        "GPIB1::19::INSTR": {"KRDG? A": "77.40", "RDGST? A": "0"},
    })
    res = v2.read_temperature_controllers(rm1, {
        "Lakeshore 350": "GPIB1::12::INSTR",
        "Lakeshore 340": "GPIB1::19::INSTR",
    })
    assert res["temperature"] == 77.40
    assert "Lakeshore 340" in res["temp_source"]
    assert "Lakeshore 350" in res["temp_errors"]

    rm2 = _MultiRM({
        "GPIB1::12::INSTR": TimeoutError("timeout on L350"),
        "GPIB1::19::INSTR": {"KRDG? A": "77.40"},
    })
    t, units, src, err = v2.read_temperature_snapshot(rm2, {
        "Lakeshore 350": "GPIB1::12::INSTR",
        "Lakeshore 340": "GPIB1::19::INSTR",
    })
    assert (t, units, err) == (77.40, "K", None)
    assert "Lakeshore 340" in src


def test_scan_instruments_read_sensors_false_defers_tp_queries():
    rm = _MultiRM({
        "GPIB1::12::INSTR": {"*IDN?": "LSCI,MODEL350,LSA2FKB,1.7", "KRDG? A": "300.0"},
        "GPIB1::19::INSTR": {"*IDN?": "LSCI,MODEL340,340219,111196", "KRDG? A": "299.0"},
    })

    class _VisaStub:
        @staticmethod
        def ResourceManager():
            return rm

    old_visa, old_avail = v2._visa, v2.PYVISA_AVAILABLE
    v2._visa, v2.PYVISA_AVAILABLE = (lambda: _VisaStub), True
    try:
        r = v2.scan_instruments(
            gauge={"resource": "ASRL3::INSTR", "baud": 9600},
            read_sensors=False,
        )
    finally:
        v2._visa, v2.PYVISA_AVAILABLE = old_visa, old_avail

    assert r["detected"]["Lakeshore 350"] == "GPIB1::12::INSTR"
    assert r["detected"]["Lakeshore 340"] == "GPIB1::19::INSTR"
    assert r["sensors_pending"] is True
    assert r["pressure_configured"] is True
    assert r["temperature"] is None
    assert r["pressure"] is None
    # Only *IDN? was sent during the bus scan -- neither KRDG? nor COM3 was touched.
    assert all(cmd == "*IDN?" for _res, cmd in rm.sent)
    assert "ASRL3::INSTR" not in rm.opened


def test_deferred_tp_refresh_protects_running_measurements_and_logs_optional():
    class _FakeProc:
        def __init__(self, key, is_utility=False):
            self.pica_script_key = key
            self.pica_is_utility = is_utility

        def is_alive(self):
            return True

    class _FakeRoot:
        def __init__(self):
            self.after_calls = []

        def after(self, ms, fn):
            self.after_calls.append((ms, fn))
            return f"id#{len(self.after_calls)}"

        def after_cancel(self, _aid):
            pass

    app = object.__new__(v2.PICALauncherV2)
    app.root = _FakeRoot()
    app._scanning = False
    app._tp_refresh_after = None
    app._tp_refresh_gen = 1
    app._tp_refresh_busy = False
    app._strips = []
    app._last_scan = {
        "available": True,
        "error": None,
        "detected": {"Lakeshore 350": "GPIB1::12::INSTR", "Lakeshore 340": "GPIB1::19::INSTR"},
        "timestamp": "10:00:00",
        "sensors_pending": True,
    }
    logs = []
    app.log = logs.append
    refreshed = []
    app._refresh_strips = lambda: refreshed.append(1)

    # Case 1: Active GPIB measurement + active TPG361 Pressure Log -> skips BOTH with zero I/O!
    app.launched_processes = [
        _FakeProc("Delta Mode R-T", is_utility=False),
        _FakeProc("TPG361 Pressure Log", is_utility=False),
    ]
    old_load = v2.load_pressure_gauge
    v2.load_pressure_gauge = lambda path=None: {"resource": "ASRL3::INSTR", "baud": 9600}
    try:
        app._start_optional_tp_refresh(1, include_temperature=True, include_pressure=True)
    finally:
        v2.load_pressure_gauge = old_load

    assert app._tp_refresh_busy is False
    assert app._last_scan["sensors_pending"] is False
    assert app._last_scan["temp_note"] == "paused: measurement running"
    assert app._last_scan["pressure_error"] == "paused: pressure logger running"
    assert any("never disturbed" in m for m in logs)
    assert any("TPG361 Pressure Log" in m for m in logs)
    assert refreshed == [1]

    # Case 2: Applying an unplugged optional gauge result logs clearly as optional.
    logs.clear()
    snap = {
        "time": datetime(2026, 12, 23, 10, 1, 0),
        "temperature": 300.0,
        "temp_units": "K",
        "temp_source": "Lakeshore 350 · L340 298.5 K",
        "temp_note": None,
        "temperatures": {
            "Lakeshore 350": {"value": 300.0, "units": "K", "source": "Lakeshore 350 · Input A"},
            "Lakeshore 340": {"value": 298.5, "units": "K", "source": "Lakeshore 340 · Input A"},
        },
        "temp_errors": {},
        "pressure": None,
        "pressure_units": None,
        "pressure_source": None,
        "pressure_error": "VI_ERROR_RSRC_NFOUND",
        "pressure_not_connected": True,
        "pressure_configured": True,
    }
    app._apply_tp_refresh(1, snap, include_temperature=True, include_pressure=True)
    assert any("optional and not required" in m for m in logs)
    assert app._last_scan["pressure_not_connected"] is True


def test_render_strip_shows_calm_optional_pressure_and_both_controllers():
    class _Lbl:
        def __init__(self):
            self.text = None

        def config(self, **kw):
            if "text" in kw:
                self.text = kw["text"]

    app = object.__new__(v2.PICALauncherV2)
    app.CLR_OK = "#0f0"
    app.CLR_TEXT = "#000"
    app.CLR_LIVE = "#0f0"
    app.CLR_TEXT_FAINT = "#888"
    app.CLR_TEXT_DIM = "#666"
    app._last_scan = {
        "available": True,
        "error": None,
        "detected": {"Lakeshore 350": "GPIB1::12::INSTR", "Lakeshore 340": "GPIB1::19::INSTR"},
        "unknown": {},
        "timestamp": "10:00:00",
        "readings_at": "10:00:02",
        "temperature": 300.12,
        "temp_units": "K",
        "temp_source": "Lakeshore 350 · L340 298.5 K",
        "temp_note": None,
        "pressure": None,
        "pressure_units": None,
        "pressure_source": None,
        "pressure_error": "VI_ERROR_RSRC_NFOUND (-1073807343)",
        "pressure_not_connected": True,
        "pressure_configured": True,
        "sensors_pending": False,
    }

    for compact in (False, True):
        strip = {
            "compact": compact,
            "chips": {},
            "temp_value": _Lbl(),
            "temp_sub": _Lbl(),
            "pres_value": _Lbl(),
            "pres_sub": _Lbl(),
        }
        app._render_strip(strip)
        assert strip["temp_value"].text == "300.12 K"
        assert "L340 298.5 K" in strip["temp_sub"].text
        assert strip["pres_value"].text == "—"
        assert strip["pres_sub"].text == "not connected (optional)"
        assert "VI_ERROR" not in strip["pres_sub"].text


def test_reload_and_tp_read_are_serialized_with_no_overlap():
    """B2 regression: a bus scan and a temperature read must never issue GPIB
    queries concurrently on the same Lakeshore."""
    import threading
    import time

    in_flight = 0
    max_overlap = 0
    guard = threading.Lock()
    entered_tp = threading.Event()

    class _OverlapRM:
        def list_resources(self):
            return ["GPIB1::12::INSTR"]

        def open_resource(self, _res):
            class _Inst:
                timeout = None

                def query(self, cmd):
                    nonlocal in_flight, max_overlap
                    with guard:
                        in_flight += 1
                        max_overlap = max(max_overlap, in_flight)
                    if cmd == "KRDG? A":
                        entered_tp.set()
                        time.sleep(0.08)
                        out = "300.0"
                    elif cmd == "RDGST? A":
                        out = "0"
                    else:
                        time.sleep(0.02)
                        out = "LSCI,MODEL350,LSA2FKB,1.7"
                    with guard:
                        in_flight -= 1
                    return out

                def close(self):
                    pass

            return _Inst()

        def close(self):
            pass

    class _VisaStub:
        @staticmethod
        def ResourceManager():
            return _OverlapRM()

    old_visa, old_avail = v2._visa, v2.PYVISA_AVAILABLE
    v2._visa, v2.PYVISA_AVAILABLE = (lambda: _VisaStub), True
    try:
        res_holder = {}
        t1 = threading.Thread(
            target=lambda: res_holder.__setitem__(
                "tp",
                v2.read_temperature_controllers(
                    _OverlapRM(), {"Lakeshore 350": "GPIB1::12::INSTR"})),
        )
        t1.start()
        assert entered_tp.wait(2.0)
        res_holder["scan"] = v2.scan_instruments(read_sensors=False, gauge=False)
        t1.join(3.0)
    finally:
        v2._visa, v2.PYVISA_AVAILABLE = old_visa, old_avail

    assert max_overlap == 1
    assert res_holder["tp"]["temperature"] == 300.0
    assert res_holder["scan"]["detected"]["Lakeshore 350"] == "GPIB1::12::INSTR"


def test_clear_during_in_flight_read_keeps_tile_cleared():
    """B3 regression: an in-flight T/P refresh or logging tick that started
    before Clear must not write stale pressure data back onto the strip."""
    app = object.__new__(v2.PICALauncherV2)
    app._tp_refresh_gen = 5
    app._tp_refresh_busy = True
    app._last_scan = {
        "available": True,
        "error": None,
        "detected": {},
        "timestamp": "10:00:00",
        "temp_at": "10:00:02",
        "temperature": 300.0,
        "temp_units": "K",
        "temp_source": "Lakeshore 350 · Input A",
        "pressure": None,
        "pressure_units": None,
        "pressure_source": None,
        "pressure_error": None,
        "pressure_not_connected": False,
        "pressure_busy": False,
        "pressure_configured": False,
        "pressure_at": None,
        "sensors_pending": False,
    }
    app.log = lambda _m: None
    app._refresh_strips = lambda: None
    app._tplog_paint_status = lambda: None

    old_gauge = {"resource": "ASRL3::INSTR", "baud": 9600}
    stale_snap = {
        "time": datetime(2026, 12, 23, 10, 5, 0),
        "temperature": 301.0,
        "temp_units": "K",
        "temp_source": "Lakeshore 350 · Input A",
        "temp_note": None,
        "temperatures": {},
        "temp_errors": {},
        "pressure": 1.2e-4,
        "pressure_units": "mbar",
        "pressure_source": "Pfeiffer TPG 361 · ASRL3::INSTR",
        "pressure_error": None,
        "pressure_not_connected": False,
        "pressure_busy": False,
        "pressure_configured": True,
    }

    old_load = v2.load_pressure_gauge
    v2.load_pressure_gauge = lambda path=None: None   # gauge was cleared!
    try:
        app._apply_tp_refresh(
            5, stale_snap, include_temperature=False, include_pressure=True,
            req_gauge=old_gauge)
        assert app._last_scan["pressure"] is None
        assert app._last_scan["pressure_configured"] is False

        lg = {"started": datetime(2026, 12, 23, 10, 0, 0), "path": None,
              "busy": True, "rows": 0, "last": "", "write_failed": False}
        app._tplog = lg
        app._tplog_apply(lg, stale_snap, req_gauge=old_gauge)
        assert app._last_scan["pressure"] is None
        assert app._last_scan["pressure_configured"] is False
    finally:
        v2.load_pressure_gauge = old_load


def test_pressure_only_refresh_preserves_temperature_timestamp():
    """B4 regression: a pressure-only refresh must update pressure_at without
    altering the older temperature reading's temp_at timestamp."""
    class _Lbl:
        def __init__(self):
            self.text = None

        def config(self, **kw):
            if "text" in kw:
                self.text = kw["text"]

    app = object.__new__(v2.PICALauncherV2)
    app.CLR_OK = "#0f0"
    app.CLR_TEXT = "#000"
    app.CLR_LIVE = "#0f0"
    app.CLR_TEXT_FAINT = "#888"
    app.CLR_TEXT_DIM = "#666"
    app._tp_refresh_gen = 2
    app._tp_refresh_busy = True
    app._last_scan = {
        "available": True,
        "error": None,
        "detected": {"Lakeshore 350": "GPIB1::12::INSTR"},
        "unknown": {},
        "timestamp": "10:00:00",
        "temp_at": "10:00:02",
        "temperature": 300.0,
        "temp_units": "K",
        "temp_source": "Lakeshore 350 · Input A",
        "temp_note": None,
        "pressure": None,
        "pressure_units": None,
        "pressure_source": None,
        "pressure_error": None,
        "pressure_not_connected": False,
        "pressure_busy": False,
        "pressure_configured": True,
        "pressure_at": None,
        "sensors_pending": False,
    }
    strip = {
        "compact": False,
        "chips": {},
        "temp_value": _Lbl(),
        "temp_sub": _Lbl(),
        "pres_value": _Lbl(),
        "pres_sub": _Lbl(),
    }
    app._strips = [strip]
    app.log = lambda _m: None

    gauge_cfg = {"resource": "ASRL3::INSTR", "baud": 9600}
    snap = {
        "time": datetime(2026, 12, 23, 15, 0, 0),
        "temperature": None,
        "temp_units": "K",
        "temp_source": None,
        "temp_note": None,
        "temperatures": {},
        "temp_errors": {},
        "pressure": 2.5e-5,
        "pressure_units": "mbar",
        "pressure_source": "Pfeiffer TPG 361 · ASRL3::INSTR",
        "pressure_error": None,
        "pressure_not_connected": False,
        "pressure_busy": False,
        "pressure_configured": True,
    }

    old_load = v2.load_pressure_gauge
    v2.load_pressure_gauge = lambda path=None: gauge_cfg
    try:
        app._apply_tp_refresh(
            2, snap, include_temperature=False, include_pressure=True,
            req_gauge=gauge_cfg)
    finally:
        v2.load_pressure_gauge = old_load

    assert app._last_scan["temp_at"] == "10:00:02"
    assert app._last_scan["pressure_at"] == "15:00:00"
    assert "as of 10:00:02" in strip["temp_sub"].text
    assert "as of 15:00:00" in strip["pres_sub"].text


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except Exception as exc:
                failures += 1
                print(f"FAIL  {name}: {exc!r}")
    print("all passed" if not failures else f"{failures} failure(s)")
    sys.exit(1 if failures else 0)
