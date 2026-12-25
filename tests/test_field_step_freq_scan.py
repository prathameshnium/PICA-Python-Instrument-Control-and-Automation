"""
Purpose: No-hardware tests for
pica/keysight/Field_Step_Freq_Scan_E4980A_GUI.py - the field-list
generator, the file-name builder, the header builder, the FETCh reply
parser, the two temperature-reply parsers (including the Cryo-con dots
case) and the unattended-run policy of the worker code.

Runnable as plain python too:
    python tests/test_field_step_freq_scan.py
"""

import inspect
import math
import os
import sys
import tempfile

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import importlib.util  # noqa: E402

# Loaded from its file under a private name, not `from pica.keysight import`:
# a package-name import at collection time caches the module bound to the
# real tkinter, and tests/test_gui_modules_initialization.py then gets that
# copy instead of one imported under its tkinter mock.
_spec = importlib.util.spec_from_file_location(
    "field_step_freq_scan_test_module",
    os.path.join(project_root, "pica", "keysight",
                 "Field_Step_Freq_Scan_E4980A_GUI.py"))
m = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = m
_spec.loader.exec_module(m)


# ----------------------------------------------------------------- field list

def test_generate_ascending_by_step():
    assert m.generate_field_list(0, 1000, step=250) == [0, 250, 500, 750, 1000]


def test_generate_descending_by_step_sign_of_step_ignored():
    assert m.generate_field_list(1000, 0, step=-250) == [1000, 750, 500, 250, 0]


def test_generate_negative_and_decimal_fields():
    assert m.generate_field_list(-2.25, 2.25, step=1.5) == [-2.25, -0.75, 0.75, 2.25]
    assert m.generate_field_list(500, -500, step=500) == [500, 0, -500]


def test_generate_end_not_on_grid_is_excluded_like_T_step_builders():
    assert m.generate_field_list(0, 1000, step=300) == [0, 300, 600, 900]


def test_generate_by_number_of_points_includes_both_ends():
    assert m.generate_field_list(-1000, 1000, points=5) == [-1000, -500, 0, 500, 1000]
    assert m.generate_field_list(11.5, 11.5, points=3) == [11.5]
    assert m.generate_field_list(7, 9, points=1) == [7]


def test_generate_no_float_drift():
    vals = m.generate_field_list(0, 1, step=0.1)
    assert vals == [round(0.1 * i, 6) for i in range(11)]


def test_generate_rejects_zero_step_and_no_spec():
    for bad in (dict(step=0), dict(), dict(points=0)):
        try:
            m.generate_field_list(0, 10, **bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad}")


def test_add_fields_keeps_user_order_and_dedupes_by_default():
    merged, skipped = m.add_fields([0, 500], [500, -500, 0.0000001, 11.5])
    assert merged == [0, 500, -500, 11.5]
    assert skipped == 2


def test_add_fields_allow_repeats_for_hysteresis_loops():
    merged, skipped = m.add_fields([0, 500, 0], [-500, 0], allow_repeats=True)
    assert merged == [0, 500, 0, -500, 0]
    assert skipped == 0


# ---------------------------------------------------------------- formatting

def test_format_field_compact_ascii():
    assert m.format_field(500) == "500"
    assert m.format_field(-500) == "-500"
    assert m.format_field(11.5) == "11.5"
    assert m.format_field(-2.25) == "-2.25"
    assert m.format_field(-0.0) == "0"
    assert m.format_field(90000.0) == "90000"


def test_oe_to_tesla_and_display():
    assert m.oe_to_tesla(10000) == 1.0
    assert m.field_display(500) == "500 Oe (0.05 T)"
    assert m.field_display(-2.25) == "-2.25 Oe (-0.000225 T)"


def test_sanitize_sample_name():
    assert m.sanitize_sample_name("Ab 12 / batch#2") == "Ab_12_batch_2"
    assert m.sanitize_sample_name("   ") == "Sample"
    assert m.sanitize_sample_name("Sample₃").isascii()


# ------------------------------------------------------------------ filename

def test_filename_first_run_positive_field():
    assert (m.build_filename("Demo07", 300, 500, "20260910_101010")
            == "Demo07_T300K_H500Oe_20260910_101010.txt")


def test_filename_negative_and_decimal_fields():
    assert (m.build_filename("Demo07", 77.5, -500, "20260910_101010")
            == "Demo07_T77.5K_H-500Oe_20260910_101010.txt")
    assert (m.build_filename("Demo07", 300, 11.5, "s")
            == "Demo07_T300K_H11.5Oe_s.txt")
    assert (m.build_filename("Demo07", 300, -2.25, "s")
            == "Demo07_T300K_H-2.25Oe_s.txt")


def test_filename_run_index_appended_for_repeats():
    assert m.build_filename("Demo07", 300, 0, "s", run_index=1) == "Demo07_T300K_H0Oe_s.txt"
    assert m.build_filename("Demo07", 300, 0, "s", run_index=2) == "Demo07_T300K_H0Oe_run2_s.txt"


def test_filename_is_ascii_even_for_unicode_sample():
    name = m.build_filename("Sampleµ", 300, 0, "s")
    assert name.isascii()


def test_unique_path_never_overwrites():
    with tempfile.TemporaryDirectory() as d:
        p1 = m.unique_path(d, "a_T300K_H0Oe_s.txt")
        assert p1 == os.path.join(d, "a_T300K_H0Oe_s.txt")
        open(p1, "w").close()
        p2 = m.unique_path(d, "a_T300K_H0Oe_s.txt")
        assert p2.endswith("a_T300K_H0Oe_s_dup2.txt")
        open(p2, "w").close()
        assert m.unique_path(d, "a_T300K_H0Oe_s.txt").endswith("_dup3.txt")


# -------------------------------------------------------------------- header

def _info(**over):
    base = dict(sample="Demo07", t_nominal=300, field_oe=-500, run_index=1,
                controller="Lake Shore 350", controller_idn="LSCI,MODEL350,1,1.0",
                controller_channel="A", lcr_idn="Keysight,E4980A,MY1,A.02",
                t_start=300.0123, t_end=300.0456, t_min=300.01, t_max=300.05,
                ac_bias=1.0, dc_bias=0.0, aper="MED", alc=True, corr=True,
                cable_len="1", delay=0.2, n_points=377, f_min="40", f_max="2e+06",
                started="2026-09-10 10:10:10", finished="2026-09-10 10:15:00",
                filename="Demo07_T300K_H-500Oe_20260910_101010.csv", status="complete")
    base.update(over)
    return base


def test_header_has_all_required_facts_and_column_line_last():
    lines = m.build_header_lines(_info())
    text = "\n".join(lines[:-1])
    assert all(l.startswith("#") for l in lines[:-1])
    assert lines[-1] == m.DATA_HEADER
    for needle in ("Sample: Demo07", "T_nominal(K): 300", "H_set(Oe): -500",
                   "-0.05 T", "Lake Shore 350", "LSCI,MODEL350",
                   "T_measured_start(K): 300.0123", "T_measured_end(K): 300.0456",
                   "E4980A", "AC level(Vrms): 1.0", "Aperture: MED",
                   "Frequency points: 377", "Started: 2026-09-10 10:10:10",
                   "Finished: 2026-09-10 10:15:00", "Status: complete",
                   "Demo07_T300K_H-500Oe_20260910_101010.csv"):
        assert needle in text, needle


def test_header_missing_temperature_says_not_recorded():
    lines = m.build_header_lines(_info(t_start=None, t_end=float("nan"),
                                       controller="no thermometer"))
    text = "\n".join(lines)
    assert "T_measured_start(K): not recorded" in text
    assert "T_measured_end(K): not recorded" in text


def test_header_is_ascii_only():
    lines = m.build_header_lines(_info(sample="Sampleµ", lcr_idn="é"))
    assert all(l.isascii() for l in lines)


def test_data_header_columns():
    cols = m.DATA_HEADER.split("\t")
    assert cols[0] == "Frequency"
    assert cols[-3:] == ["T_set(K)", "H_set(Oe)", "T_measured(K)"]
    assert len(cols) == 22          # 19 legacy columns + 3 identifiers


def test_header_includes_rad_per_s_for_omega():
    lines = m.build_header_lines(_info())
    assert any("rad/s" in line for line in lines)


def test_collect_lcr_params_rejects_negative_delay_and_non_finite():
    class _V:
        def __init__(self, v):
            self._v = v

        def get(self):
            return self._v

    def make_gui(ac="1.0", dc="0.0", delay="0.2"):
        gui = object.__new__(m.FieldStepFreqScanGUI)
        gui.lcr_combobox = _V("GPIB1::17::INSTR")
        gui.aper_combobox = _V("MED")
        gui.cable_len_combobox = _V("1")
        gui.var_alc = _V(True)
        gui.var_corr = _V(True)
        gui.entries = {
            "ac_bias": _V(ac),
            "dc_bias": _V(dc),
            "delay": _V(delay),
        }
        return gui

    ok = make_gui()._collect_lcr_params()
    assert ok["delay"] == 0.2

    for bad in (
        dict(delay="-0.1"),
        dict(delay="nan"),
        dict(delay="inf"),
        dict(ac="nan"),
        dict(ac="-inf"),
        dict(dc="inf"),
    ):
        try:
            make_gui(**bad)._collect_lcr_params()
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad}")


def test_w_measure_records_per_point_T_and_guards_overload():
    import queue as _q

    class _FakeLCR:
        def __init__(self, replies):
            self.replies = list(replies)
            self.idn = "Keysight,E4980A,MY1,A.02"

        def initialize_instrument(self, _params):
            return self.idn

        def perform_measurement(self, _freq, _delay):
            return self.replies.pop(0)

        def close_instrument(self):
            pass

    class _FakeThermo:
        def __init__(self, readings):
            self.readings = list(readings)
            self.idn = "LSCI,MODEL350,1,1.0"

        def read_temperature(self):
            return self.readings.pop(0)

        def close(self):
            pass

    def run_case(lcr_replies, thermo_readings):
        with tempfile.TemporaryDirectory() as d:
            gui = object.__new__(m.FieldStepFreqScanGUI)
            gui.lcr = _FakeLCR(lcr_replies)
            gui.thermo = (_FakeThermo(thermo_readings)
                          if thermo_readings is not None else None)
            gui.stop_event = m.threading.Event()
            gui._events = _q.Queue()
            gui.T_POLL_IN_SCAN_S = 0.0
            gui.log = lambda _msg: None
            gui._post = lambda *ev: gui._events.put(ev)
            job = {
                "sample": "S1",
                "t_nominal": 300.0,
                "field_oe": 500.0,
                "field_idx": 0,
                "run_index": 1,
                "save_dir": d,
                "params": {
                    "ac_bias": 1.0, "dc_bias": 0.0, "delay": 0.0,
                    "aper": "MED", "alc_enabled": True,
                    "corr_enabled": True, "cable_len": "1",
                    "lcr_visa": "GPIB1::17::INSTR",
                },
                "frequencies": [100.0, 200.0, 300.0, 400.0],
                "thermo_kind": (m.THERMO_LS350
                                if thermo_readings is not None
                                else m.THERMO_NONE),
                "thermo_channel": "A",
            }
            gui._w_measure(job)
            events = []
            while not gui._events.empty():
                events.append(gui._events.get_nowait())
            done = [ev[1] for ev in events if ev[0] == "scan_done"][0]
            with open(done["file"], encoding="ascii") as fh:
                data_lines = [ln.strip() for ln in fh
                              if ln.strip() and not ln.startswith("#")]
            header = data_lines[0].split("\t")
            rows = [ln.split("\t") for ln in data_lines[1:]]
            return header, rows

    header, rows = run_case(
        [
            (10.0, -1000.0, 0),          # normal
            (10.0, -1000.0, 1),          # status == 1 overload
            (9.9e37, 0.0, 0),            # E4980A sentinel
            (10.0, float("inf"), -1),    # status == -1 + non-finite
        ],
        [
            (300.0, "300.0"),            # t_start
            (300.25, "300.25"),          # pt 0
            (300.50, "300.50"),          # pt 1
            (None, "-------"),           # pt 2 fault
            (301.00, "301.00"),          # pt 3 recovered
            (301.10, "301.10"),          # t_end
        ],
    )
    assert header[-3:] == ["T_set(K)", "H_set(Oe)", "T_measured(K)"]
    assert len(rows) == 4
    # Derived columns 1..18 valid on row 0, NaN on rows 1..3
    assert all(math.isfinite(float(v)) for v in rows[0][1:19])
    for r in rows[1:]:
        assert all(math.isnan(float(v)) for v in r[1:19]), r[1:19]
    # Per-point measured temperatures
    assert abs(float(rows[0][-1]) - 300.25) < 1e-4
    assert abs(float(rows[1][-1]) - 300.50) < 1e-4
    assert math.isnan(float(rows[2][-1]))
    assert abs(float(rows[3][-1]) - 301.00) < 1e-4
    assert abs(float(rows[0][-3]) - 300.0) < 1e-4
    assert abs(float(rows[0][-2]) - 500.0) < 1e-4

    # Disconnected thermometer -> T_measured(K) is NaN on every row
    _, rows_no_t = run_case(
        [(10.0, -1000.0, 0)] * 4,
        None,
    )
    assert all(math.isnan(float(r[-1])) for r in rows_no_t)


def test_e4980a_vdc_idc_monitors_unchanged_with_opt001_comment():
    src = inspect.getsource(m.LCR_Backend.initialize_instrument)
    assert 'inst.write(":FUNC:SMON:VDC OFF")' in src
    assert 'inst.write(":FUNC:SMON:IDC OFF")' in src
    assert "Option 001" in src


def test_run_lock_widgets_and_connected_channel_display():
    class _DummyWidget:
        def __init__(self):
            self.states = []

        def config(self, **kw):
            if "state" in kw:
                self.states.append(kw["state"])

    gui = object.__new__(m.FieldStepFreqScanGUI)
    expected = (
        "btn_gen_fields", "btn_add_field", "btn_remove_fields",
        "btn_move_up", "btn_move_down", "btn_reverse_fields",
        "btn_clear_fields", "btn_set_current",
        "ent_sample", "ent_tnom", "ent_channel",
        "btn_thermo", "btn_thermo_disconnect",
    )
    for name in expected:
        setattr(gui, name, _DummyWidget())
    gui._set_run_controls_state("disabled")
    assert all(getattr(gui, n).states[-1] == "disabled" for n in expected)
    gui._set_run_controls_state("normal")
    assert all(getattr(gui, n).states[-1] == "normal" for n in expected)

    # _update_temp_headline uses _thermo_channel_connected, not live entry text
    class _Lbl:
        def __init__(self):
            self.text = ""

        def config(self, **kw):
            if "text" in kw:
                self.text = kw["text"]

    class _Ent:
        def get(self):
            return "D"

    gui.lbl_temp = _Lbl()
    gui.lbl_temp_sub = _Lbl()
    gui.ent_channel = _Ent()
    gui._thermo_kind_connected = m.THERMO_CC34
    gui._thermo_channel_connected = "B"
    gui._thermo_idn = "Cryo-con 34"
    gui._update_temp_headline(77.5, "77.5")
    assert "channel B" in gui.lbl_temp_sub.text
    assert "channel D" not in gui.lbl_temp_sub.text


def test_w_scan_visa_preserves_termination_defaults_and_skips_asrl():
    class _FakeDev:
        def __init__(self, idn):
            self._idn = idn
            self.timeout = None
            self.attrs_set = []

        def __setattr__(self, name, value):
            if name in ("read_termination", "write_termination"):
                raise AssertionError(f"must not set {name}")
            object.__setattr__(self, name, value)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def query(self, cmd):
            assert cmd == "*IDN?"
            return self._idn

    opened = []

    class _FakeRM:
        def list_resources(self):
            return [
                "ASRL1::INSTR",
                "GPIB1::23::INSTR",
                "GPIB1::17::INSTR",
            ]

        def open_resource(self, addr):
            opened.append(addr)
            if "17" in addr:
                return _FakeDev("Keysight,E4980A,MY1,A.02")
            return _FakeDev("Cryo-con Model 34")

    gui = object.__new__(m.FieldStepFreqScanGUI)
    gui.lcr = type("_L", (), {"rm": _FakeRM()})()
    gui.log = lambda _msg: None
    posted = []
    gui._post = lambda *ev: posted.append(ev)

    old_avail = m.PYVISA_AVAILABLE
    m.PYVISA_AVAILABLE = True
    try:
        gui._w_scan_visa()
    finally:
        m.PYVISA_AVAILABLE = old_avail

    assert opened == ["GPIB1::23::INSTR", "GPIB1::17::INSTR"]
    assert posted[0][0] == "visa_list"
    assert "E4980A" in posted[0][2]


def test_tk_thread_checks_thermo_kind_connected():
    import re
    for fn in (m.FieldStepFreqScanGUI._schedule_T_poll,
               m.FieldStepFreqScanGUI.start_measurement):
        src = inspect.getsource(fn)
        assert not re.search(r"\bself\.thermo\b", src), fn.__name__
        assert "_thermo_kind_connected" in src, fn.__name__


def test_on_scan_failed_displays_message_without_overwrite():
    import ast
    import textwrap
    src_fail = inspect.getsource(m.FieldStepFreqScanGUI._on_scan_failed)
    assert "SCAN FAILED - {detail}" in src_fail
    assert "self.log(" in src_fail

    # _w_measure must not post a second status right after scan_failed
    src_meas = inspect.getsource(m.FieldStepFreqScanGUI._w_measure)
    assert ast.parse(textwrap.dedent(src_meas)) is not None
    lines = src_meas.splitlines()
    for i, ln in enumerate(lines):
        if 'scan_failed' in ln:
            tail = "\n".join(lines[i + 1:i + 4])
            assert '_post("status"' not in tail, tail


# --------------------------------------------------------------- FETCh parser

def test_parse_fetch_reply_three_fields():
    assert m.parse_fetch_reply("+1.23456E+03,-4.56789E+05,+0\n") == (1234.56, -456789.0, 0)


def test_parse_fetch_reply_status_and_missing_status():
    a, b, st = m.parse_fetch_reply("1.0,2.0,+1")
    assert (a, b, st) == (1.0, 2.0, 1)
    assert m.parse_fetch_reply("1.0,2.0") == (1.0, 2.0, 0)


def test_parse_fetch_reply_garbage_raises():
    for bad in ("", "abc", "1.0"):
        try:
            m.parse_fetch_reply(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


# ------------------------------------------------------- temperature parsers

def test_lakeshore_parser():
    assert m.parse_lakeshore_temperature("+2.95000E+02\r\n") == 295.0
    assert m.parse_lakeshore_temperature("77.35") == 77.35
    assert m.parse_lakeshore_temperature("77.35,300.1") == 77.35
    assert m.parse_lakeshore_temperature("") is None
    assert m.parse_lakeshore_temperature("garbage") is None


class _ScriptedInstrument:
    """Replies from a list; an exception instance in it is raised."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.queries = []

    def query(self, command):
        self.queries.append(command)
        reply = self.replies.pop(0) if len(self.replies) > 1 \
            else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _bare_ls350(replies):
    link = object.__new__(m.Lakeshore350_Link)
    link.channel = "A"
    link.instrument = _ScriptedInstrument(replies)
    return link


def test_a_lakeshore_fault_reading_of_zero_is_no_reading():
    """The 350 answers KRDG? with 0 for a sensor fault. The parser's
    docstring said the CALLER flags it; no caller did, so 0.0 K went into
    t_min and the header's 'min(K): 0.0000'. 25 Sep 2026 audit."""
    for raw in ("+0.00000E+00", "0", "0.000"):
        value, echoed = _bare_ls350([raw]).read_temperature()
        assert value is None, (raw, value)
        assert echoed == raw.strip()
    value, _ = _bare_ls350(["+2.95000E+02\r\n"]).read_temperature()
    assert value == 295.0


def test_a_lakeshore_reading_that_is_not_a_number_is_no_reading():
    value, _ = _bare_ls350(["garbage"]).read_temperature()
    assert value is None


def test_the_tolerant_read_never_raises_and_reconnects_once():
    """A thermometer glitch must not kill a scan: one reconnect, then
    None - and never a second reconnect inside the same read."""
    class DeadThermo:
        def __init__(self):
            self.reads = 0
            self.reconnects = 0

        def read_temperature(self):
            self.reads += 1
            raise IOError("VI_ERROR_TMO")

        def reconnect(self):
            self.reconnects += 1

    gui = object.__new__(m.FieldStepFreqScanGUI)
    gui.thermo = DeadThermo()
    gui.lines = []
    gui.log = gui.lines.append
    value, raw = gui._w_read_T_tolerant()
    assert value is None and raw == "comm error", (value, raw)
    assert gui.thermo.reads == 2 and gui.thermo.reconnects == 1


def test_the_tolerant_read_recovers_after_one_reconnect():
    class OnceDead:
        def __init__(self):
            self.calls = 0

        def read_temperature(self):
            self.calls += 1
            if self.calls == 1:
                raise IOError("VI_ERROR_TMO")
            return 77.35, "77.350"

        def reconnect(self):
            pass

    gui = object.__new__(m.FieldStepFreqScanGUI)
    gui.thermo = OnceDead()
    gui.log = lambda msg: None
    assert gui._w_read_T_tolerant() == (77.35, "77.350")


def test_the_tolerant_read_without_a_thermometer_is_quietly_none():
    gui = object.__new__(m.FieldStepFreqScanGUI)
    gui.thermo = None
    assert gui._w_read_T_tolerant() == (None, "")


def test_cryocon_parser_numbers():
    assert m.parse_cryocon_temperature("77.350") == 77.35
    assert m.parse_cryocon_temperature("77.350K") == 77.35
    assert m.parse_cryocon_temperature("2.9501E+02\r\n") == 295.01
    assert m.parse_cryocon_temperature("77.350;300.000") == 77.35


def test_cryocon_parser_status_strings_are_no_reading():
    for status in (".......", "-------", "....", "---", "N/A", "NACK", ""):
        assert m.parse_cryocon_temperature(status) is None, status


# ----------------------------------------------------------- impedance maths

def test_impedance_parameters_ideal_capacitor():
    f = 1000.0
    C = 1e-9
    X = -1.0 / (2 * math.pi * f * C)
    vals = m.calculate_impedance_parameters(f, 0.0, X)
    assert len(vals) == 18
    assert abs(vals[4] - C) / C < 1e-9          # Cp
    assert abs(vals[2]) < 1e-15                 # G ~ 0
    assert abs(vals[15] - 2 * math.pi * f) < 1e-9   # omega


def test_default_grid_is_the_frequency_scan_grid():
    g = m.default_sweep_frequencies()
    assert g[0] == 40 and g[-1] == 2000000 and len(g) == 377


# ----------------------------------------------------- unattended-run policy

def test_worker_measure_uses_fsync_and_never_a_messagebox():
    src = inspect.getsource(m.FieldStepFreqScanGUI._w_measure)
    assert "fsync" in inspect.getsource(m.FieldStepFreqScanGUI._durable_write)
    assert "_durable_write" in src
    assert "messagebox" not in src
    for fn in (m.FieldStepFreqScanGUI._apply_event,
               m.FieldStepFreqScanGUI._on_scan_finished,
               m.FieldStepFreqScanGUI._on_scan_failed,
               m.FieldStepFreqScanGUI._worker_loop):
        assert "messagebox" not in inspect.getsource(fn), fn.__name__


def test_measurement_retries_same_point_after_comm_recovery():
    src = inspect.getsource(m.FieldStepFreqScanGUI._w_measure)
    assert "_w_comm_recover" in src and "while idx" in src and "continue" in src


def test_start_is_idempotent_and_stop_is_a_flag():
    src = inspect.getsource(m.FieldStepFreqScanGUI.start_measurement)
    assert src.strip().splitlines()[1].strip().startswith("if self.is_running")
    assert "stop_event.set()" in inspect.getsource(m.FieldStepFreqScanGUI.stop_measurement)


def test_thermometer_links_are_read_only():
    import ast
    for cls in (m.Lakeshore350_Link, m.CryoconLink):
        # Look at CODE only (string constants that are SCPI commands), not at
        # docstrings or comments that merely mention *RST.
        tree = ast.parse(inspect.getsource(cls))
        commands = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        commands.append(arg.value)
                    elif isinstance(arg, ast.JoinedStr):
                        commands.append("".join(v.value for v in arg.values
                                                if isinstance(v, ast.Constant)))
                if isinstance(node.func, ast.Attribute):
                    assert node.func.attr != "write", cls.__name__
        assert not any("*RST" in c for c in commands), cls.__name__
        assert all("?" in c for c in commands
                   if c.startswith(("*", "KRDG", "INPUT"))), cls.__name__
    assert "KRDG?" in inspect.getsource(m.Lakeshore350_Link.read_temperature)
    assert "INPUT?" in inspect.getsource(m.CryoconLink.read_temperature)


def test_cryocon_link_refuses_commands_without_question_mark():
    link = m.CryoconLink.__new__(m.CryoconLink)
    link.instrument = object()
    link._last_io = 0.0
    try:
        link.query("*RST")
    except ValueError:
        return
    raise AssertionError("CryoconLink.query accepted a non-query command")


def test_cryocon_idn_markers_include_spaced_spelling():
    assert "CRYOCON" in m.CRYOCON_IDN_MARKERS
    assert "CRYO-CON" in m.CRYOCON_IDN_MARKERS
    assert "CRYO CON" in m.CRYOCON_IDN_MARKERS


def test_cryocon_verify_units_requires_kelvin():
    for ok_reply in ("K", "K\r\n", "k"):
        link = m.CryoconLink.__new__(m.CryoconLink)
        link.channel = "B"
        link.instrument = _ScriptedInstrument([ok_reply])
        link._last_io = 0.0
        assert link.verify_units() == "K"
        assert link.instrument.queries == ["INPUT B:UNITS?"]

    for bad_reply in ("C", "F", "V", ""):
        link = m.CryoconLink.__new__(m.CryoconLink)
        link.channel = "A"
        link.instrument = _ScriptedInstrument([bad_reply])
        link._last_io = 0.0
        try:
            link.verify_units()
        except ValueError as exc:
            assert "channel A" in str(exc) and "Kelvin" in str(exc)
        else:
            raise AssertionError(f"Expected ValueError for units {bad_reply!r}")


def test_cryocon_init_rejects_non_kelvin_and_closes_session():
    class _FakeInst:
        def __init__(self):
            self.timeout = None
            self.closed = False
            self.queries = []

        def query(self, cmd):
            self.queries.append(cmd)
            if cmd == "*IDN?":
                return "Cryo Con Model 34, Rev 3.03A"
            if cmd == "INPUT C:UNITS?":
                return "C"
            raise AssertionError(f"Unexpected query: {cmd}")

        def close(self):
            self.closed = True

    inst = _FakeInst()

    class _FakeRM:
        def open_resource(self, addr):
            return inst

    class _FakePyvisa:
        ResourceManager = staticmethod(_FakeRM)

    old_pyvisa = m.pyvisa
    old_sleep = m.time.sleep
    m.pyvisa = _FakePyvisa
    m.time.sleep = lambda *_a, **_k: None
    try:
        try:
            m.CryoconLink("GPIB1::23::INSTR", channel="C", log=lambda _msg: None)
        except ValueError as exc:
            assert "channel C" in str(exc) and "'C'" in str(exc)
        else:
            raise AssertionError("Expected ValueError for non-Kelvin channel")
        assert inst.closed is True
        assert inst.queries == ["*IDN?", "INPUT C:UNITS?"]
    finally:
        m.pyvisa = old_pyvisa
        m.time.sleep = old_sleep


def test_lakeshore350_open_warns_when_350_missing_from_idn():
    class _FakeInst:
        def __init__(self, idn):
            self.idn = idn
            self.timeout = None

        def query(self, cmd):
            assert cmd == "*IDN?"
            return self.idn

    for idn, expect_warn in (
        ("LSCI,MODEL350,12345,1.0", False),
        ("LSCI,MODEL340,12345,1.0", True),
    ):
        logs = []
        link = m.Lakeshore350_Link.__new__(m.Lakeshore350_Link)
        link.address = "GPIB1::12::INSTR"
        link._log = logs.append
        link.rm = type("_RM", (), {"open_resource": lambda _s, _a: _FakeInst(idn)})()
        link._open()
        assert link.idn == idn
        if expect_warn:
            assert any("WARNING" in line and "350" in line for line in logs), logs
        else:
            assert not logs, logs


def test_thermometer_defaults():
    assert m.THERMO_DEFAULT_ADDR[m.THERMO_LS350] == "GPIB1::12::INSTR"
    assert m.THERMO_DEFAULT_ADDR[m.THERMO_CC34] == "GPIB1::23::INSTR"
    assert m.open_thermometer(m.THERMO_NONE, "", "A") is None


def test_registered_in_launchers():
    with open(os.path.join(project_root, "pica", "main.py"), encoding="utf-8") as fh:
        assert "Field_Step_Freq_Scan_E4980A_GUI.py" in fh.read()
    with open(os.path.join(project_root, "pica", "main_v2.py"), encoding="utf-8") as fh:
        assert "LCR Field Step Freq. Scan (PPMS, manual H)" in fh.read()
    with open(os.path.join(project_root, "pica", "cli.py"), encoding="utf-8") as fh:
        assert "pica.keysight.Field_Step_Freq_Scan_E4980A_GUI" in fh.read()


def test_bias_off_is_only_said_after_the_read_back():
    """Real E4980A backend on a fake link. Link lost in the sweep, then
    Stop: the bias stays on, and the program must not say it is off."""
    import types
    from unittest.mock import patch

    def run(dc_bias, lose_link_after):
        inst = types.SimpleNamespace(stat=0, volt=0.0, points=0, sent=[])

        def write(cmd):
            if inst.points >= lose_link_after:
                raise OSError("no reply")
            inst.sent.append(cmd)
            if cmd.startswith(":BIAS:STAT "):
                inst.stat = int(cmd.endswith("ON"))
            elif cmd.startswith(":BIAS:VOLT "):
                inst.volt = float(cmd.split()[-1])
            elif cmd == ":TRIG:IMM":
                inst.points += 1

        def query(cmd):
            write(cmd)
            return {"*IDN?": "Keysight,E4980A,SIM,A.02", "*OPT?": "001",
                    ":SYST:ERR?": '+0,"No error"', "*OPC?": "1",
                    ":FUNC:IMP?": "RX", ":BIAS:VOLT?": str(inst.volt),
                    ":BIAS:STAT?": str(inst.stat),
                    ":FETC?": "+1.00000E+01,-1.00000E+03,+0"}[cmd]
        inst.write, inst.query = write, query
        inst.close = lambda: None

        gui = object.__new__(m.FieldStepFreqScanGUI)
        with patch.object(m, "pyvisa", None):
            gui.lcr = m.LCR_Backend()

        def open_resource(address):
            if inst.points >= lose_link_after:
                raise OSError("no instrument")
            return inst
        gui.lcr.rm = types.SimpleNamespace(open_resource=open_resource)
        gui.thermo, gui.stop_event = None, m.threading.Event()
        logs, events = [], []
        gui.log, gui._post = logs.append, lambda *ev: events.append(ev)
        calls = []

        def backoff(attempt):               # Stop after one failed reconnect
            calls.append(attempt)
            if len(calls) > 1:
                gui.stop_event.set()
            return not gui.stop_event.is_set()
        gui._w_wait_backoff = backoff
        with tempfile.TemporaryDirectory() as d, \
                patch.object(m.time, "sleep", lambda s: None):
            gui._w_measure({
                "sample": "S1", "t_nominal": 300.0, "field_oe": 0.0,
                "field_idx": 0, "run_index": 1, "save_dir": d,
                "params": {"ac_bias": 1.0, "dc_bias": dc_bias, "delay": 0.0,
                           "aper": "MED", "alc_enabled": True,
                           "corr_enabled": True, "cable_len": "1",
                           "lcr_visa": "GPIB0::17::INSTR"},
                "frequencies": [100.0, 200.0, 300.0, 400.0],
                "thermo_kind": m.THERMO_NONE, "thermo_channel": "A"})
        return inst, logs, [ev for ev in events if ev[0] != "point"]

    said = "E4980A: bias off, session closed."
    # Normal scan with bias: read back, then said.
    inst, logs, events = run(1.0, 99)
    assert inst.stat == 0 and said in logs, logs
    assert ":BIAS:STAT?" in inst.sent
    assert events[-1][0] == "scan_done", events[-1]
    assert events[-1][1]["status"] == "complete", events[-1]
    assert events[-1][1]["points"] == inst.points == 4
    # Link lost with the bias on: a log line, and the banner comes last.
    inst, logs, events = run(1.0, 2)
    assert inst.stat == 1 and inst.volt == 1.0
    assert said not in logs, logs
    assert any("NOT confirmed off" in s for s in logs), logs
    assert [ev[0] for ev in events[-3:]] == ["scan_done", "status", "beep"]
    assert "BIAS NOT CONFIRMED OFF" in events[-2][1]
    # No bias used: nothing to warn about, and nothing extra is sent.
    inst, logs, events = run(0.0, 2)
    assert not any("confirmed off" in s for s in logs), logs
    inst, logs, events = run(0.0, 99)
    assert ":BIAS:STAT?" not in inst.sent and said in logs


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except Exception as e:
                failed += 1
                print(f"FAIL  {name}: {e}")
    print("all passed" if not failed else f"{failed} failed")
    sys.exit(1 if failed else 0)
