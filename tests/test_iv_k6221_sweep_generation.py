"""Sweep generation and zero handling of IV_K6221_DC_Sweep_GUI.py (v1.7).

The K6221 + K2182 passthrough I-V module carries its own pure generator
(build_sweep_points / parse_custom_list / check_sweep_limits). Checked here:

  linear      N points from Start to Stop inclusive, ends exact, zero is a
              legal Start, Stop or interior point (the v1.6 truthiness bug
              refused "0" with "All fields ... are required");
  log         even in log10|I|, sign of Start kept, refuses 0 or a zero
              crossing with a message that names the Custom List way out;
  custom      every separator, order kept, exact 0 kept, first bad token
              named; parse_custom_list is byte-identical to the K2400 copy
              so List Maker output reads the same everywhere;
  limits      |I| above 105 mA refused before the instrument is touched;
  GUI         _collect_params accepts 0 uA / 0 s entries, scales uA -> A,
              and the resistance written for I = 0 is NaN, not inf.

Runnable as plain Python as well as under pytest.
"""

import importlib.util
import inspect
import math
import os
import sys
import tempfile

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import matplotlib  # noqa: E402
matplotlib.use("Agg")

PATH = os.path.join(REPO_ROOT, "pica", "keithley", "delta_mode", "IV_K6221_DC_Sweep_GUI.py")
K2400_PATH = os.path.join(REPO_ROOT, "pica", "keithley", "k2400", "IV_K2400_GUI.py")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


M = _load("iv_k6221_sweep_gen", PATH)


def _raises(fn, *needle):
    try:
        fn()
    except ValueError as e:
        for n in needle:
            assert n.lower() in str(e).lower(), (n, str(e))
        return str(e)
    raise AssertionError("no ValueError raised")


# ---------------------------------------------------------------------------
# linear
# ---------------------------------------------------------------------------

def test_linear_ends_exact_and_passes_through_zero():
    pts = M.build_sweep_points(M.SWEEP_LINEAR, start_val=-10, stop_val=10, num_points=21)
    assert len(pts) == 21 and pts[0] == -10.0 and pts[-1] == 10.0
    assert 0.0 in list(pts)
    assert np.allclose(np.diff(pts), 1.0)


def test_linear_zero_start_or_stop_is_legal():
    assert list(M.build_sweep_points(M.SWEEP_LINEAR, 0, 10, 3)) == [0.0, 5.0, 10.0]
    assert list(M.build_sweep_points(M.SWEEP_LINEAR, 10, 0, 3)) == [10.0, 5.0, 0.0]


def test_linear_point_count_validation():
    _raises(lambda: M.build_sweep_points(M.SWEEP_LINEAR, 0, 1, 1), "2 or more")
    _raises(lambda: M.build_sweep_points(M.SWEEP_LINEAR, 0, 1, "x"), "whole number")


# ---------------------------------------------------------------------------
# log
# ---------------------------------------------------------------------------

def test_log_sweep_is_even_in_decades_and_keeps_sign():
    pts = M.build_sweep_points(M.SWEEP_LOG, start_val=-1, stop_val=-1000, num_points=4)
    assert np.allclose(pts, [-1, -10, -100, -1000])
    assert pts[0] == -1.0 and pts[-1] == -1000.0


def test_log_sweep_refuses_zero_and_zero_crossing():
    for a, b in ((0, 10), (10, 0), (-1, 1)):
        msg = _raises(lambda: M.build_sweep_points(M.SWEEP_LOG, a, b, 5), "zero")
        assert "Custom List" in msg


# ---------------------------------------------------------------------------
# custom
# ---------------------------------------------------------------------------

def test_custom_list_every_separator_and_exact_zero():
    for text in ("0, 1, 2, 5", "0;1;2;5", "0 1 2 5", "0\t1\t2\t5", "0\n1\n2\n5", "0,\n 1 ;2\t5\n"):
        assert M.parse_custom_list(text) == [0.0, 1.0, 2.0, 5.0], repr(text)
    pts = M.build_sweep_points(M.SWEEP_CUSTOM, custom_values=[5, 0, -5, 0])
    assert list(pts) == [5.0, 0.0, -5.0, 0.0]


def test_custom_list_names_bad_token_and_refuses_empty():
    assert "'abc'" in _raises(lambda: M.parse_custom_list("0, abc, 1"), "not a number")
    _raises(lambda: M.parse_custom_list("   \n"), "empty")
    _raises(lambda: M.parse_custom_list("1, inf"), "finite")
    _raises(lambda: M.build_sweep_points(M.SWEEP_CUSTOM, custom_values=[]), "empty")


def test_custom_parser_identical_to_the_k2400_copy():
    """The List Maker is verified against the K2400 parser; the K6221 copy
    must be the same code so the verification carries over."""
    k2400 = _load("iv_k2400_for_k6221_test", K2400_PATH)
    assert inspect.getsource(M.parse_custom_list) == inspect.getsource(k2400.parse_custom_list)
    assert inspect.getsource(M.check_sweep_limits) == inspect.getsource(k2400.check_sweep_limits)
    assert inspect.getsource(M.ascii_label) == inspect.getsource(k2400.ascii_label)
    assert M.parse_custom_list(M.CUSTOM_LIST_EXAMPLE) == k2400.parse_custom_list(M.CUSTOM_LIST_EXAMPLE)


def test_unknown_sweep_type_refused():
    _raises(lambda: M.build_sweep_points("Delta", 0, 1, 3), "unknown")


# ---------------------------------------------------------------------------
# limits
# ---------------------------------------------------------------------------

def test_k6221_limit_is_105_ma():
    assert M.K6221_MAX_CURRENT_A == 0.105
    M.check_sweep_limits(np.array([0.105, -0.105]), M.K6221_MAX_CURRENT_A, "A")
    _raises(lambda: M.check_sweep_limits(np.array([0.1051]), M.K6221_MAX_CURRENT_A, "A"), "limit")
    _raises(lambda: M.check_sweep_limits(np.array([]), 1, "A"), "no points")


# ---------------------------------------------------------------------------
# GUI-level validation without a Tk root
# ---------------------------------------------------------------------------

class _Entry:
    def __init__(self, text):
        self.text = text

    def get(self, *a):
        return self.text


def _gui(sweep_type, start="-10", stop="10", points="21", custom="", delay="0.2",
         initial="2", compliance="10", visa="GPIB0::13::INSTR", save=None, name="S"):
    gui = object.__new__(M.Passthrough_IV_GUI)
    gui.sweep_type_var = _Entry(sweep_type)
    gui.entries = {"Sample Name": _Entry(name), "Start Current": _Entry(start),
                   "Stop Current": _Entry(stop), "Num Points": _Entry(points),
                   "Delay": _Entry(delay), "Initial Delay": _Entry(initial),
                   "Compliance": _Entry(compliance)}
    gui.k6221_cb = _Entry(visa)
    gui.custom_list_text = _Entry(custom)
    gui.save_path = tempfile.gettempdir() if save is None else save
    return gui


def test_collect_params_accepts_zero_start_and_zero_delays():
    params, pts = _gui(M.SWEEP_LINEAR, start="0", stop="10", points="11",
                       delay="0", initial="0")._collect_params()
    assert pts[0] == 0.0 and math.isclose(pts[-1], 10e-6)
    assert params['delay'] == 0.0 and params['initial_delay'] == 0.0
    assert math.isclose(params['max_abs_current_A'], 10e-6)

    with tempfile.TemporaryDirectory() as d:
        g = _gui(M.SWEEP_LINEAR, start="0", stop="10", points="11")
        g.data_filepath = os.path.join(d, "lin.dat")
        g._write_file_header(params, len(pts))
        with open(g.data_filepath, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    assert "# Start current (uA): 0" in lines and "# Stop current (uA): 10" in lines
    assert "# Sweep type: Start -> Stop (linear)" in lines


def test_collect_params_scales_micro_amps_and_checks_limit():
    _, pts = _gui(M.SWEEP_LINEAR, start="-1000", stop="1000", points="3")._collect_params()
    assert np.allclose(pts, [-1e-3, 0, 1e-3])
    _raises(lambda: _gui(M.SWEEP_LINEAR, start="0", stop="200000", points="3")._collect_params(), "limit")


def test_collect_params_custom_list_in_micro_amps():
    params, pts = _gui(M.SWEEP_CUSTOM, custom="0, 1, 2; 5\n0")._collect_params()
    assert np.allclose(pts, np.array([0, 1, 2, 5, 0]) * 1e-6)
    assert params['custom_list_str'].strip() == "0, 1, 2; 5\n0"


def test_collect_params_messages():
    _raises(lambda: _gui(M.SWEEP_LINEAR, name="")._collect_params(), "Sample Name")
    _raises(lambda: _gui(M.SWEEP_LINEAR, visa="")._collect_params(), "6221")
    _raises(lambda: _gui(M.SWEEP_LINEAR, save="")._collect_params(), "save location")
    _raises(lambda: _gui(M.SWEEP_LINEAR, delay="-1")._collect_params(), "negative")
    _raises(lambda: _gui(M.SWEEP_LINEAR, compliance="0")._collect_params(), "Compliance")
    _raises(lambda: _gui(M.SWEEP_LINEAR, compliance="200")._collect_params(), "105")
    _raises(lambda: _gui(M.SWEEP_LINEAR, compliance="0.05")._collect_params(), "0.1")
    _raises(lambda: _gui(M.SWEEP_LINEAR, delay="nan")._collect_params(), "finite")
    _raises(lambda: _gui(M.SWEEP_LINEAR, points="1")._collect_params(), "2 or more")
    _raises(lambda: _gui(M.SWEEP_LOG, start="0", stop="10")._collect_params(), "zero")
    _raises(lambda: _gui(M.SWEEP_CUSTOM, custom="1, two")._collect_params(), "'two'")


# ---------------------------------------------------------------------------
# data file: header and the I = 0 row
# ---------------------------------------------------------------------------

class _Null:
    def __getattr__(self, name):
        return lambda *a, **k: None


def test_zero_current_row_is_nan_not_inf():
    gui = _gui(M.SWEEP_CUSTOM, custom="0, 1, 0")
    params, pts = gui._collect_params()
    with tempfile.TemporaryDirectory() as d:
        gui.data_filepath = os.path.join(d, "t.dat")
        gui._write_file_header(params, len(pts))
        gui.log = lambda *a, **k: None
        gui.data_storage = {'current': [], 'voltage': [], 'resistance': []}
        gui.line_main = gui.line_sub = gui.ax_main = gui.ax_sub = gui.figure = gui.canvas = _Null()
        gui._update_ui_with_point(0.0, 1e-6)
        gui._update_ui_with_point(1e-6, 2e-3)
        with open(gui.data_filepath, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    assert lines[0].startswith("# Program: K6221/2182 I-V Sweep v")
    assert any(l.startswith("# Sweep type: Custom List") for l in lines)
    assert any(l == "# Custom list (uA): 0, 1, 0" for l in lines)
    for key in ("# Number of points: 3", "# Max |current| (A): 1.000000e-06", "# Compliance (V): 10",
                "# Step delay (s): 0.2", "# Initial settle delay (s): 2",
                "# Columns: set current in A, measured voltage in V, resistance V/I in Ohm"):
        assert key in lines, key
    assert lines[lines.index("# Resistance is NaN where the set current is 0 A") + 1] ==         "Set Current (A),Measured Voltage (V),Resistance (Ohm),Compliance"
    assert all(ord(ch) < 128 for l in lines if l.startswith("#") for ch in l), "header must be ASCII"
    rows = [l for l in lines if l and not l.startswith("#")][1:]
    assert rows[0].split(",")[2] == "nan", rows[0]
    assert "inf" not in rows[0]
    assert math.isclose(float(rows[1].split(",")[2]), 2000.0)
    assert math.isnan(gui.data_storage['resistance'][0])


def test_header_sweep_type_label_is_ascii():
    assert M.ascii_label(M.SWEEP_LINEAR) == "Start -> Stop (linear)"
    assert M.ascii_label("Custom Current List (µA)") == "Custom Current List (uA)"


# ---------------------------------------------------------------------------
# PICA plotter (utils/PlotterUtil_GUI.py) must read the file as written
# ---------------------------------------------------------------------------

def test_data_file_loads_in_the_pica_plotter():
    plotter_mod = _load("plotter_for_k6221_test",
                        os.path.join(REPO_ROOT, "pica", "utils", "PlotterUtil_GUI.py"))
    cls = next(getattr(plotter_mod, n) for n in dir(plotter_mod)
               if isinstance(getattr(plotter_mod, n), type)
               and hasattr(getattr(plotter_mod, n), "_read_data_from_file"))
    plotter = object.__new__(cls)          # the reader needs no Tk widgets
    cases = ((M.SWEEP_CUSTOM, dict(custom="0, 1, 2, 5, 2, 1, 0")),
             (M.SWEEP_LINEAR, dict(start="-10", stop="10", points="5")))
    with tempfile.TemporaryDirectory() as d:
        for sweep_type, kw in cases:
            gui = _gui(sweep_type, **kw)
            params, pts = gui._collect_params()
            gui.data_filepath = os.path.join(d, "f.dat")
            gui._write_file_header(params, len(pts))
            for i, c in enumerate(pts):
                v = 1000.0 * c
                gui._append_row(float(c), v, v / c if c else float('nan'),
                                [False, True, None][i % 3])
            headers, delim, arr = plotter._read_data_from_file(gui.data_filepath)
            assert headers == ["Set Current (A)", "Measured Voltage (V)", "Resistance (Ohm)", "Compliance"]
            assert delim == ","
            assert arr.shape == (len(pts), 4)
            assert np.allclose(arr[:, 0], pts)
            zero = arr[:, 0] == 0
            assert np.all(np.isnan(arr[zero, 2])) and np.all(np.isfinite(arr[~zero, 2]))


class Units:
    """A 6221 on GPIB with a 2182 on its RS-232 port, on a clock of its own.

    replies: what READ? gives for each point: a str (sent whole), a list of
    str (sent in parts) or (delay_s, str) for a late one.

    As in the lab logs of 28 Dec 2026: a 2182 answer comes with two line feeds,
    nothing to hand over is one; SOUR:DELT:ARM? takes 2.42 s after an abort;
    STAT:MEAS:COND? is 128 or, in compliance, 136; EVEN? is 0 or, after it, 169."""
    K6221 = {"*RST", "*CLS", "*IDN?", "SOUR:SWE:ABOR", "SOUR:CLE:IMM", "SOUR:DELT:ARM?", "SOUR:CURR",
             "SOUR:CURR:RANG:AUTO", "SOUR:CURR:COMP", "OUTP:STAT", "OUTP?", "SYST:ERR?",
             "STAT:MEAS:COND?", "STAT:MEAS:EVEN?", "SYST:COMM:SER:SEND", "SYST:COMM:SER:ENT?"}
    K2182 = {"*RST", "*CLS", "*OPC?", ":INIT:CONT", ":ABOR", ":SENS:FUNC", ":SENS:CHAN",
             ":SENS:VOLT:CHAN1:RANG:AUTO", ":FORM:ELEM", ":TRIG:SOUR", ":TRIG:COUN", ":SAMP:COUN",
             ":SENS:VOLT:CHAN1:DFIL:TCON", ":SENS:VOLT:CHAN1:DFIL:WIND", ":SENS:VOLT:CHAN1:DFIL",
             ":SYST:ERR?", ":READ?"}

    def __init__(self, replies=(), idn="KEITHLEY INSTRUMENTS INC.,MODEL 6221,1,D04",
                 cable=True, output_works=True, stuck_on=False, armed=False, comp=None,
                 deaf=False, silent_ent=False, ent_faults=()):
        self.now, self.replies, self.idn = 0.0, list(replies), idn
        self.cable, self.output_works, self.stuck_on, self.armed = cable, output_works, stuck_on, armed
        self.comp = comp or (lambda phase: 0)     # phase: "settling", "reading" -> 0 or 8
        self.phase, self.latch, self.clears = "idle", 0, 0
        self.deaf, self.silent_ent, self.ent_faults = deaf, silent_ent, list(ent_faults)
        self.output, self.closed, self.rx = False, False, []
        self.writes, self.relayed, self.refused = [], [], []
        self.timeout, self.aborted = None, False

    def sleep(self, seconds):
        self.now += seconds

    def clear(self):
        self.clears += 1
        self.deaf = False

    def close(self):
        self.closed = True

    def write(self, command):
        self.writes.append(command)
        head, _, rest = command.partition(" ")
        if head not in self.K6221:
            self.refused.append(("6221", command))
        if head == "SOUR:CURR":
            self.phase = "settling"
            self.latch |= self.comp(self.phase)
        if head == "OUTP:STAT":
            self.output = (rest == "ON" and self.output_works) or self.stuck_on
        elif head == "SOUR:SWE:ABOR":
            self.armed, self.aborted = False, True
        elif head == "SYST:COMM:SER:SEND":
            relayed = rest[1:-1]
            if rest != f'"{relayed}"' or '"' in relayed:
                self.refused.append(("6221", "not one double-quoted string", command))
                return
            self.relayed.append(relayed)
            if relayed.split()[0] not in self.K2182:
                self.refused.append(("2182", relayed))
            if self.cable:
                self._k2182(relayed)

    def _k2182(self, command):
        if command == "*OPC?":
            self.rx.append((self.now + 0.1, "1"))
        elif command == ":SYST:ERR?":
            self.rx.append((self.now + 0.1, '+0,"No error"'))
        elif command == ":READ?":
            self.phase = "reading"
            self.latch |= self.comp(self.phase)
            reply = self.replies.pop(0) if self.replies else "+1.0E-03"
            wait = 3.0
            if isinstance(reply, tuple):
                wait, reply = reply
            for i, part in enumerate([reply] if isinstance(reply, str) else reply):
                if part:
                    self.rx.append((self.now + wait + 0.01 * i, part))

    def query(self, command):
        self.write(command)
        if self.deaf:
            raise TimeoutError("VI_ERROR_TMO")
        if command == "SYST:COMM:SER:ENT?":
            if self.ent_faults and ":READ?" in self.relayed:
                raise self.ent_faults.pop(0)
            if self.rx and self.rx[0][0] <= self.now:
                part = self.rx.pop(0)[1]
                return part + ("\n" if self.rx else "\n\n")
            if self.silent_ent:
                self.now += self.timeout / 1000
                raise TimeoutError("VI_ERROR_TMO")
            return "\n"
        if command == "STAT:MEAS:COND?":
            return f"{128 | self.comp('steady')}\n"
        if command == "STAT:MEAS:EVEN?":
            latch, self.latch = self.latch, 0
            return f"{161 | latch if latch else 0}\n"
        if command == "SOUR:DELT:ARM?" and self.aborted:
            self.aborted = False
            self.now += min(2.42, self.timeout / 1000)
            if self.timeout < 2420:
                raise TimeoutError("VI_ERROR_TMO")
        return {"*IDN?": self.idn, "OUTP?": "1" if self.output else "0", "SYST:ERR?": '0,"No error"',
                "SOUR:DELT:ARM?": "1" if self.armed else "0"}[command]


def _run(units, points=(1e-6,), stop_after=None):
    """One whole sweep through the real worker. Returns (rows, log, backend)."""
    class Event:
        flag = False

        def wait(self, seconds):
            units.sleep(seconds)
            if stop_after is not None and units.now > stop_after:
                self.flag = True
            return self.flag

        def set(self):
            self.flag = True

    class RM:
        def open_resource(self, _address):
            return units

    logs, rows = [], []
    backend = object.__new__(M.Backend_Passthrough)
    backend.rm, backend.k6221, backend.log, backend.stop_event = RM(), None, logs.append, Event()
    gui = object.__new__(M.Passthrough_IV_GUI)
    gui.backend, gui.log, gui.is_running = backend, logs.append, True

    class Root:
        def after(self, _ms, fn, *args):
            if args:
                rows.append(args)
    gui.root = Root()
    clock = M.time
    M.time = type("T", (), {"sleep": staticmethod(units.sleep),
                            "monotonic": staticmethod(lambda: units.now)})
    try:
        gui._sweep_worker({'k6221_visa': "GPIB0::13::INSTR", 'compliance': 10.0, 'initial_delay': 2.0,
                           'delay': 0.2}, points)
    finally:
        M.time = clock
    return rows, "\n".join(logs), backend


def test_sweep_sends_only_commands_the_two_units_know():
    """-113 seen in the lab, Dec 2026. Headers from the 6221 manual (622x-901-01
    Rev. C, Sec. 14) and the 2182 manual (2182A-900-01 Rev. B, Tables 12-1 to 14-12).
    What goes on to the 2182 must stand in double quotes (622x-901-01 Rev. C,
    Table 10-2 note 7, p. 10-9)."""
    u = Units()
    rows, log, backend = _run(u, (1e-6, 2e-6))
    assert u.refused == [] and "completed" in log
    assert rows == [(1e-6, 1e-3, False), (2e-6, 1e-3, False)]
    assert u.closed and not u.output and backend.off_problem == "" and backend.k6221 is None
    assert "FETC?" not in u.relayed and u.relayed.count(":READ?") == 2
    off, last_2182 = u.writes.index("OUTP:STAT OFF"), len(u.writes) - 1
    assert off < last_2182                       # source off before the 2182 clean-up


def test_another_instrument_gets_nothing_but_the_question():
    for idn in ("LSCI,MODEL350,6221001,1.0", "+1.662210E-03", ""):
        u = Units(idn=idn)
        rows, log, _b = _run(u)
        assert set(u.writes) == {"*IDN?"} and u.closed and rows == []
        assert u.clears == (0 if "LSCI" in idn else 1)     # not even a device clear
        assert "No Keithley 6221" in log


def test_a_6221_that_answers_only_after_a_clear():
    u = Units(deaf=True, armed=True)
    rows, log, _b = _run(u)
    assert "completed" in log and len(rows) == 1


def test_delta_run_left_armed_is_ended_before_the_reset():
    u = Units(armed=True)
    _run(u)
    assert not u.armed and u.writes.index("SOUR:SWE:ABOR") < u.writes.index("*RST")


def test_missing_cable_or_open_interlock_ends_before_the_first_point():
    u = Units(cable=False)
    rows, log, _b = _run(u)
    assert rows == [] and "RS-232 cable" in log and "OUTP:STAT ON" not in u.writes
    u = Units(output_works=False)
    rows, log, _b = _run(u)
    assert rows == [] and "interlock" in log


def test_reply_in_parts_and_overflow():
    u = Units(replies=[["+1.2345", "6789E-03"], "+9.9E37", "+5.0E+00"])
    rows, _log, _b = _run(u, (1e-6, 2e-6, 3e-6))
    assert rows[0] == (1e-6, 1.23456789e-3, False)
    assert math.isnan(rows[1][1]) and rows[1][2] is False
    assert rows[2] == (3e-6, 5.0, False)


def test_compliance_counts_only_during_the_reading():
    for where, flag in (("settling", False), ("reading", True), ("steady", True)):
        rows, _log, _b = _run(Units(comp=lambda phase, w=where: 8 if phase == w else 0), (1e-6, 2e-6))
        assert [r[2] for r in rows] == [flag, flag], where


def test_ent_that_keeps_silent_or_fails_once():
    rows, log, _b = _run(Units(silent_ent=True), (1e-6, 2e-6))
    assert [r[1] for r in rows] == [1e-3, 1e-3] and "completed" in log
    rows, log, _b = _run(Units(silent_ent=True, cable=False))
    assert rows == [] and "RS-232 cable" in log
    rows, log, _b = _run(Units(ent_faults=[TimeoutError("VI_ERROR_TMO")]), (1e-6, 2e-6))
    assert [r[1] for r in rows] == [1e-3, 1e-3] and "completed" in log
    u = Units(ent_faults=[OSError("VI_ERROR_CONN_LOST")])
    rows, log, _b = _run(u, (1e-6, 2e-6))
    assert "RUNTIME ERROR" in log and u.closed and not u.output


def test_reply_that_comes_just_before_the_limit():
    rows, _log, _b = _run(Units(replies=[(M.Backend_Passthrough.READ_LIMIT_S - 0.02, "+2.0E-03")]))
    assert rows[0][1] == 2e-3


def test_late_or_cut_reply_is_never_the_next_point():
    u = Units(replies=[(12.3, "+7.0E-01"), "+2.0E-03", "+1.2345", "+3.0E-03"])
    rows, log, _b = _run(u, (1e-6, 2e-6, 3e-6, 4e-6))
    v = [r[1] for r in rows]
    assert math.isnan(v[0]) and v[1] == 2e-3 and math.isnan(v[2]) and v[3] == 3e-3
    assert "completed" in log


def test_reply_cut_inside_the_exponent():
    for cut in ("+1.23456789E-0", "+1.23456789E-", "+1.23456789"):
        rows, _log, _b = _run(Units(replies=[cut]))
        assert math.isnan(rows[0][1]), cut


def test_three_misses_in_a_row_end_the_sweep_with_the_output_off():
    u = Units(replies=[""] * 9)
    rows, log, _b = _run(u, [1e-6] * 9)
    assert len(rows) == 3 and all(math.isnan(r[1]) for r in rows)
    assert "sweep ended" in log and not u.output and u.closed


def test_stop_during_a_reading_and_an_output_that_stays_on():
    u = Units()
    rows, log, backend = _run(u, [1e-6] * 50, stop_after=20.0)
    assert 0 < len(rows) < 50 and "aborted by user" in log and not u.output
    u = Units(stuck_on=True)
    _rows, log, backend = _run(u)
    assert "CRITICAL" in log and backend.off_problem


def test_closing_the_window_leaves_the_instruments_to_the_worker():
    done, called = [], []
    gui = object.__new__(M.Passthrough_IV_GUI)

    class Worker:
        alive = True

        def is_alive(self):
            return self.alive
    gui.sweep_thread, gui.is_running, gui.log = Worker(), True, lambda *a: None
    gui.stop_button = _Null()
    gui.backend = type("B", (), {"off_problem": "", "stop_event": M.threading.Event(),
                                 "close": lambda self: called.append("close")})()

    class Root:
        def after(self, _ms, fn, *args):
            done.append(fn)

        def destroy(self):
            called.append("destroy")
    gui.root = Root()
    gui._on_closing()
    assert called == [] and gui.backend.stop_event.is_set()
    done.pop()()                                 # still busy
    assert called == []
    gui.sweep_thread.alive = False
    done.pop()()
    done.pop()()
    assert called == ["close", "destroy"]


def test_closing_warns_when_the_last_switch_off_failed(monkeypatch):
    shown = []
    monkeypatch.setattr(M.messagebox, "showwarning", lambda *a, **k: shown.append(a))
    gui = object.__new__(M.Passthrough_IV_GUI)
    gui.log, gui.root = lambda *a: None, _Null()

    class Backend:
        off_problem = ""

        def close(self):
            self.off_problem = "OUTP? = 1"
    gui.backend = Backend()
    gui._on_closing()
    assert shown


if __name__ == "__main__":
    failures = 0
    for name in [n for n in list(globals()) if n.startswith("test_")]:
        try:
            globals()[name]()
            print(f"PASS  {name}")
        except Exception as e:  # noqa: BLE001
            failures += 1
            print(f"FAIL  {name}: {e!r}")
    print("ALL PASSED" if not failures else f"{failures} FAILED")
    sys.exit(1 if failures else 0)
