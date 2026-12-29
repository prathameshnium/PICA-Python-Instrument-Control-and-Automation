"""E4980A programs: a fault in the middle of a run must not end it, lose rows
or save wrong numbers. Simulated meter only, no window is opened."""
import builtins
import importlib
import os
import queue
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccr_dielectric_test_support as S  # noqa: E402
import step_freq_ccr_test_support as SS  # noqa: E402

K = "pica.keysight."
STEP = ["Step_Frequency_Scan_E4980A_GUI", "Step_Frequency_Scan_L340_E4980A_GUI"]
CCR = ["Step_Frequency_Scan_CCR_E4980A_GUI", "Temprature_Scan_CCR_E4980A_GUI",
       "Temprature_Scan_Passive_CCR_E4980A_GUI"]
PASSIVE = [f"Temprature_Scan_Passive{x}_E4980A_GUI" for x in ("", "_L340", "_CC34")]
HEATED = ["Temprature_Scan_E4980A_GUI", "Temprature_Scan_L340_E4980A_GUI"]
PPMS = [f"PPMS_{a}{b}_E4980A_GUI" for a in ("Sync_Freq_Scan", "Dielectric_Master_Tscan_Fscan")
        for b in ("", "_CC34", "_L340")]
IDLE = STEP + CCR + HEATED + PASSIVE + PPMS + ["Field_Step_Freq_Scan_E4980A_GUI"]   # LCR-IDLE-1
RX_REPLY = [1.0e3, -2.0e5, 0.0]
CPD_REPLY = [1.0e-12, 5.0e-3, 0.0]           # what a freshly switched-on meter answers


class SimE4980A:
    """Remembers its settings; faults are switched on by the tests."""

    def __init__(self):
        self.timeout, self.mode, self.bias, self.stuck = 0, "CPD", False, False
        self.link, self.replies, self.log, self.points = True, [], [], 0

    def _alive(self):
        if not self.link:
            raise OSError("VI_ERROR_TMO")

    def write(self, cmd):
        self._alive()
        self.log.append(cmd)
        if cmd.startswith("*RST"):
            self.mode = "CPD"
        elif cmd == ":FUNC:IMP RX":
            self.mode = "RX"
        elif cmd.startswith(":BIAS:STAT"):
            self.bias = cmd.endswith("ON") or self.stuck

    def query(self, cmd):
        if cmd == ":FETC?":                  # the field scan reads it as text
            return ",".join(map(str, self.query_ascii_values(cmd)))
        self._alive()
        return {"*IDN?": "Keysight Technologies,E4980A,MY1,A.02", "*OPT?": "001",
                "*OPC?": "1", ":SYST:ERR?": '+0,"No error"', ":BIAS:VOLT?": "0",
                ":BIAS:STAT?": str(int(self.bias)), ":FUNC:IMP?": self.mode,
                ":CORR:LENG?": "1", ":CORR:METH?": "SING"}.get(cmd, "0")

    def query_ascii_values(self, cmd):
        self._alive()
        self.points += 1
        if self.replies:
            return self.replies.pop(0)
        return list(RX_REPLY if self.mode == "RX" else CPD_REPLY)

    def clear(self):
        self._alive()

    def close(self):
        pass

    def power_cycle(self):
        self.mode, self.bias = "CPD", False


PARAMS = {"lcr_visa": "GPIB0::17::INSTR", "ac_bias": 1.0, "dc_bias": 0.0, "aper": "MED",
          "alc_enabled": False, "corr_enabled": True, "cable_len": "1", "delay": 0.0,
          "sample_name": "S"}


@pytest.fixture
def clock(monkeypatch):
    """time.sleep returns at once and moves the clocks on."""
    real, wall, state = time.monotonic, time.time, SimpleNamespace(offset=0.0)
    monkeypatch.setattr(time, "monotonic", lambda: real() + state.offset)
    monkeypatch.setattr(time, "time", lambda: wall() + state.offset)
    monkeypatch.setattr(time, "sleep", lambda s: setattr(state, "offset", state.offset + s))
    return state


def _backend(mod, meter, **changes):
    lcr = mod.LCR_Backend()
    lcr.rm = SimpleNamespace(open_resource=lambda *a, **k: meter)
    lcr.initialize_instrument({**PARAMS, **changes})
    return lcr


@pytest.fixture
def disk(monkeypatch):
    """disk.full = True: nothing more can be written by the program."""
    state = SimpleNamespace(full=False)

    class Handle:
        def __init__(self, fh):
            self._fh = fh

        def write(self, data):
            if state.full:
                raise OSError(28, "No space left on device")
            return self._fh.write(data)

        def __getattr__(self, name):
            return getattr(self._fh, name)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self._fh.close()

    state.use = lambda mod: monkeypatch.setattr(
        mod, "open", lambda *a, **k: Handle(builtins.open(*a, **k)), raising=False)
    return state


# ---------------------------------------------------- meter reset while waiting

@pytest.mark.parametrize("name", IDLE)
def test_a_meter_switched_off_during_a_long_wait_is_noticed(name, clock):
    """It would answer with Cp-D numbers, saved as R and X."""
    meter = SimE4980A()
    lcr = _backend(importlib.import_module(K + name), meter)
    meter.power_cycle()
    clock.offset += 1800                     # the first setpoint is reached
    with pytest.raises(ConnectionError, match="CPD"):
        lcr.perform_measurement(1e3, 0)
    lcr.close_instrument()
    lcr.initialize_instrument(PARAMS)        # what the run does after the error
    assert lcr.perform_measurement(1e3, 0)[:2] == tuple(RX_REPLY[:2])
    clock.offset += 1800                     # next setpoint, meter untouched
    assert lcr.perform_measurement(1e3, 0)[:2] == tuple(RX_REPLY[:2])


@pytest.mark.parametrize("name", IDLE)
def test_no_extra_query_between_the_points_of_a_sweep(name, clock):
    meter = SimE4980A()
    lcr = _backend(importlib.import_module(K + name), meter)
    asked, query = [], meter.query
    meter.query = lambda cmd: asked.append(cmd) or query(cmd)
    for f in (1e3, 2e3, 3e3):
        lcr.perform_measurement(f, 0.1)
    assert [c for c in asked if c != ":FETC?"] == ["*OPC?"] * 3


@pytest.mark.parametrize("name", IDLE)
def test_the_mode_is_asked_after_every_failed_point(name, clock):
    """A restart can be faster than RECHECK_IDLE_S; a command then fails."""
    meter = SimE4980A()
    lcr = _backend(importlib.import_module(K + name), meter)
    lcr.perform_measurement(1e3, 0)
    meter.link = False
    with pytest.raises(OSError):
        lcr.perform_measurement(1e3, 0)
    meter.link = True
    meter.power_cycle()
    with pytest.raises(ConnectionError, match="CPD"):
        lcr.perform_measurement(1e3, 0)


@pytest.mark.parametrize("name", IDLE)
def test_a_reset_during_a_long_delay_is_noticed(name, clock):
    meter = SimE4980A()
    lcr = _backend(importlib.import_module(K + name), meter)
    lcr.perform_measurement(1e3, 15)
    write = meter.write

    def reset_after_freq(cmd):
        write(cmd)
        if cmd.startswith(":FREQ"):
            meter.power_cycle()
    meter.write = reset_after_freq
    with pytest.raises(ConnectionError, match="CPD"):
        lcr.perform_measurement(2e3, 15)


ALL = (STEP + CCR + HEATED + PPMS + PASSIVE
       + ["Frequency_Scan_E4980A_GUI", "Field_Step_Freq_Scan_E4980A_GUI", "Time_Scan_Dielectric_E4980A_GUI"])


def _points(name, meter):
    """Every way the program takes a point."""
    mod = importlib.import_module(K + name)
    lcr = _backend(mod, meter)
    query = meter.query
    meter.query = lambda cmd: (",".join(map(str, meter.query_ascii_values(cmd))) if cmd == ":FETC?"
                               else query(cmd))
    out = [lcr.perform_measurement]
    if hasattr(mod, "TimeScan_Backend"):
        scan = mod.TimeScan_Backend()
        scan.lcr = lcr
        out.append(scan.measure_point)
    return out


@pytest.mark.parametrize("name", ALL)
def test_every_program_refuses_a_reply_without_a_status(name, clock):
    meter = SimE4980A()
    for take in _points(name, meter):
        assert tuple(take(1e3, 0)) == (1e3, -2e5, 0)
        meter.replies = [[1e3, -2.0]]
        with pytest.raises(ValueError):
            take(1e3, 0)


@pytest.mark.parametrize("name", ALL)
def test_every_program_notices_a_restart_during_a_long_delay(name, clock):
    meter = SimE4980A()
    takes = _points(name, meter)
    write = meter.write

    def reset_after_freq(cmd):
        write(cmd)
        if cmd.startswith(":FREQ"):
            meter.power_cycle()
    for take in takes:
        meter.mode = "RX"
        assert tuple(take(1e3, 15)) == (1e3, -2e5, 0)            # a good one passes
        meter.write = reset_after_freq
        with pytest.raises(ConnectionError):
            take(2e3, 15)
        meter.write = write


@pytest.mark.parametrize("name", IDLE)
def test_a_stray_reply_does_not_pass_for_the_mode(name, clock):
    meter = SimE4980A()
    lcr = _backend(importlib.import_module(K + name), meter)
    clock.offset += 60
    meter.mode = "+1"
    with pytest.raises(ConnectionError):
        lcr.perform_measurement(1e3, 0)


@pytest.mark.parametrize("last", [":FUNC:IMP RX", ":FORM ASC", ":TRIG:SOUR BUS"])
@pytest.mark.parametrize("name", STEP + CCR + HEATED + PPMS + ["Field_Step_Freq_Scan_E4980A_GUI"])
def test_no_point_after_a_set_up_that_stopped_half_way(name, last, clock):
    """The link is lost once more while the meter is set up again."""
    meter = SimE4980A()
    lcr = _backend(importlib.import_module(K + name), meter)
    write = meter.write

    def lose(cmd):
        if cmd == last:
            raise OSError("VI_ERROR_TMO")
        write(cmd)
    meter.write = lose
    with pytest.raises(OSError):
        lcr.initialize_instrument(dict(PARAMS))
    meter.write = write
    with pytest.raises(ConnectionError):
        lcr.perform_measurement(1e3, 0)
    lcr.close_instrument()
    lcr.initialize_instrument(dict(PARAMS))
    query = meter.query
    meter.query = lambda cmd: "+1.0E+03,-2.0E+05,+0" if cmd == ":FETC?" else query(cmd)
    assert lcr.perform_measurement(1e3, 0)[:2] == tuple(RX_REPLY[:2])


@pytest.mark.parametrize("name", HEATED)
def test_heated_scan_after_a_reset_while_the_start_temperature_was_reached(name, clock):
    mod = importlib.import_module(K + name)
    meter, logs = SimE4980A(), []
    both = object.__new__(mod.Combined_Backend)
    both.lcr, both.params = _backend(mod, meter), dict(PARAMS)
    both.lakeshore = MagicMock()
    both.lakeshore.get_temperature.return_value = 100.0
    both.lakeshore.get_reading_status.return_value = (0, "")
    both.lakeshore.get_heater_status.return_value = (0, "No error")
    both._meter_answers = lambda: None
    both.SAFETY_KILL_TEMP_K = 350.0
    both.meter = mod.MeterRetry("E4980A", logs.append, check=both._restore_meter)
    meter.power_cycle()
    clock.offset += 7200
    points = both.measure_frequency_sweep([1e3, 2e3, 3e3], 0)["points"]
    values = [p[2:4] for p in points]
    assert values[0][0] != values[0][0]                     # NaN, never the Cp-D numbers
    assert values[1:] == [tuple(RX_REPLY[:2])] * 2, logs


@pytest.mark.parametrize("fault", ["one lost reply and a restart", "restart unseen in a wait"])
@pytest.mark.parametrize("name", CCR)
def test_ccr_whole_run_never_saves_cp_d_numbers(name, fault, clock, monkeypatch, tmp_path):
    mod = S.load(f"pica/keysight/{name}.py")
    meter, freqs = SimE4980A(), (1e3, 1e4, 1e5)
    init = mod.LCR_Backend.__init__

    def with_meter(self, *a, **k):
        init(self, *a, **k)
        self.rm = SimpleNamespace(open_resource=lambda *a, **k: meter)
    monkeypatch.setattr(mod.LCR_Backend, "__init__", with_meter)
    if hasattr(mod, "RECONNECT_BACKOFF_S"):
        monkeypatch.setattr(mod, "RECONNECT_BACKOFF_S", (0,))
    fetch, seen = meter.query_ascii_values, []

    def faulty(cmd):
        seen.append(cmd)
        if len(seen) == 5 and fault.startswith("one"):
            meter.power_cycle()
            raise OSError("VI_ERROR_TMO")
        return fetch(cmd)
    meter.query_ascii_values = faulty

    def with_wait(ls350):
        """A minute between two points, spent on the temperature controller."""
        ask, waited = ls350.query, []

        def query(cmd):
            if len(seen) == 5 and not fault.startswith("one") and not waited:
                waited.append(1)
                meter.power_cycle()
                clock.offset += 60
            return ask(cmd)
        ls350.query = query
        return ls350
    adapter = mod.AnalyzerPanel.ADAPTER
    if "Step" in name:
        cfg = SS.step_cfg(mod, freqs, [10.0, 12.0], folder=str(tmp_path))
        g = S.make_gui(mod, "StepFreqScanCCRGUI", with_wait(SS.FollowLS350(t0=9.0)), S.FakeLS340(), adapter)
    elif "Passive" in name:
        cfg = S.cooling_cfg(mod, freqs, stop_temp=295.0, folder=str(tmp_path))
        g = S.make_gui(mod, "DielectricCCRSensingGUI", with_wait(S.FakeLS350(300.0, 280.0, 0.25)), S.FakeLS340(), adapter)
    else:
        cfg = S.heating_cfg(mod, freqs, target=12.0, folder=str(tmp_path))
        g = S.make_gui(mod, "DielectricCCRHeatingGUI", with_wait(S.FakeLS350(4.0, 12.0, 0.25)), S.FakeLS340(), adapter)
    try:
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    text = "\n".join(S.logs(msgs))
    assert not [m for k, m in msgs if k == "error"], text
    assert meter.log.count(":FUNC:IMP RX") == 2, text       # Start and one new set-up
    rows = [x.split("\t") for p in tmp_path.glob("*.txt")
            for x in p.read_text(encoding="utf-8").splitlines() if x[:1].isdigit()]
    assert len(rows) >= 6
    column = mod.DATA_HEADER.split("\t").index("chi") if "Step" not in name else 11
    assert {float(r[column]) for r in rows} == {RX_REPLY[1]}, rows


# ------------------------------- a missed point: the right row in the right file

class SimByFrequency(SimE4980A):
    """R = f/10, X = -f, so a value in the wrong file shows. Replies wait in an
    output queue: a late one answers the next question unless it is cleared.
    (Worse than the lab E4980A: it drops the old reply, with -410, 28 Dec 2026.)"""

    def __init__(self):
        super().__init__()
        self.freq, self.late, self.fetches, self.fault = 1e3, [], 0, None

    def write(self, cmd):
        super().write(cmd)
        if cmd.startswith(":FREQ "):
            self.freq = float(cmd.split()[1])
        elif cmd == ":ABOR" or cmd.startswith("*RST"):
            self.late.clear()

    def query(self, cmd):
        answer = super().query(cmd)
        if self.late:
            self.late.append([1.0] if cmd == "*OPC?" else answer)
            return self.late.pop(0)
        return answer

    def query_ascii_values(self, cmd):
        self._alive()
        self.fetches += 1
        answer = [self.freq / 10, -self.freq, 0.0] if self.mode == "RX" else list(CPD_REPLY)
        if self.fetches == 5 and self.fault:
            if self.fault == "late reply":
                self.late.append(answer)
            elif self.fault == "power cut":
                self.power_cycle()
            elif self.fault == "short reply":
                return [1.0]
            raise OSError("VI_ERROR_TMO")
        if self.late:
            self.late.append(answer)
            return self.late.pop(0)
        return answer

    def clear(self):
        self.late.clear()

    def close(self):
        self.late.clear()


def _check_files(paths, header):
    """{f: path}. Every row belongs to the frequency of its file, or is NaN."""
    names, counts = header.split("\t"), []
    omega, x, r = names.index("Omega"), names.index("chi"), names.index("R(Rs)")
    for f, path in paths.items():
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        rows = [[float(v) for v in line.split("\t")] for line in lines
                if line and (line[0].isdigit() or line[0] == "-")]
        good = [row for row in rows if row[x] == row[x]]
        assert all(len(row) == len(names) and row[0] == row[0] for row in rows), path   # T is there
        assert all(row[x] == pytest.approx(-f) and row[r] == pytest.approx(f / 10)
                   and row[omega] == pytest.approx(6.283185 * f) for row in good), (path, good)
        counts.append((len(rows), len(good)))
    return counts


FAULTS = ["late reply", "power cut", "short reply", "lost reply"]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", CCR[1:])
def test_ccr_t_scan_missed_point_is_in_the_right_file(name, fault, clock, monkeypatch, tmp_path):
    mod = S.load(f"pica/keysight/{name}.py")
    meter, freqs = SimByFrequency(), (1e3, 1e4, 1e5)
    meter.fault = fault
    init = mod.LCR_Backend.__init__

    def with_meter(self, *a, **k):
        init(self, *a, **k)
        self.rm = SimpleNamespace(open_resource=lambda *a, **k: meter)
    monkeypatch.setattr(mod.LCR_Backend, "__init__", with_meter)
    if hasattr(mod, "RECONNECT_BACKOFF_S"):
        monkeypatch.setattr(mod, "RECONNECT_BACKOFF_S", (0,))
    passive = "Passive" in name
    make_cfg = S.cooling_cfg if passive else S.heating_cfg
    ls350 = S.FakeLS350(300.0, 280.0, 0.25) if passive else S.FakeLS350(4.0, 12.0, 0.25)
    cfg = make_cfg(mod, freqs, folder=str(tmp_path))
    g = S.make_gui(mod, "DielectricCCRSensingGUI" if passive else "DielectricCCRHeatingGUI",
                   ls350, S.FakeLS340(), mod.AnalyzerPanel.ADAPTER)
    try:
        msgs = S.run_worker(g, cfg)
    finally:
        g._restore()
    assert not [m for k, m in msgs if k == "error"], S.logs(msgs)
    paths = {f: str(tmp_path / f"{cfg['base']}-{mod.freq_tag(f)}Hz.txt") for f in freqs}
    counts = _check_files(paths, mod.DATA_HEADER)
    assert all(rows == good for rows, good in counts), counts      # a missed point is left out
    # the main table: each value beside its own frequency, a missed one as NaN
    _h, rows, data = S.run_log_table(cfg)
    names = rows[_h]
    f_col, cp_col = names.index("Freq_Hz"), names.index("Cp_F")
    lost = sum(row[cp_col] == "NaN" for row in data)
    assert lost == 0 if passive else 1 <= lost <= 2, data
    assert sum(good for _rows, good in counts) == len(data) - lost
    for row in data:
        if row[cp_col] != "NaN":
            f = float(row[f_col])
            want = -(-f) / ((f / 10) ** 2 + f ** 2) / (6.283185307 * f)
            assert float(row[cp_col]) == pytest.approx(want, rel=1e-4)


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", HEATED + PASSIVE)
def test_t_scan_missed_point_is_in_the_right_file(name, fault, clock, tmp_path):
    """Real sweeps, real recovery, real files."""
    mod = importlib.import_module(K + name)
    meter, freqs = SimByFrequency(), [1e3, 1e4, 1e5]
    both = object.__new__(mod.Combined_Backend)
    both.lcr, both.params = _backend(mod, meter), dict(PARAMS)
    both.lakeshore = MagicMock()
    both.lakeshore.get_temperature.return_value = 100.0
    both.lakeshore.read_temperature_tolerant.return_value = 100.0
    both.lakeshore.get_reading_status.return_value = (0, "")
    both.lakeshore.get_heater_status.return_value = (0, "No error")
    both.lakeshore.get_heater_output.return_value = 0.0
    both.cryocon = both.lakeshore                    # its name in the Cryocon edition
    both.SAFETY_KILL_TEMP_K = 350.0
    heated = name in HEATED
    if heated:
        both._meter_answers = lambda: None
        both.meter = mod.MeterRetry("E4980A", lambda t: None, check=both._restore_meter)
    g, logs = object.__new__(mod.Integrated_CT_GUI), []
    g.log, g._pending_rows, g._write_error_logged = logs.append, [], False
    g.freq_filepaths = {f: str(tmp_path / f"{int(f)}.txt") for f in freqs}
    g.status_log_path = str(tmp_path / "status.txt")
    meter.fault = fault
    for _ in range(5):
        try:
            cycle = both.measure_frequency_sweep(freqs, 0)
        except (OSError, IndexError, ValueError):
            assert not heated
            cycle = both.take_partial_cycle()
            both.lcr.close_instrument()
            both.lcr.initialize_instrument(both.params)
        g._save_cycle_to_files(cycle)
    counts = _check_files(g.freq_filepaths, mod.Integrated_CT_GUI.DATA_HEADER)
    missed = sum(rows - good for rows, good in counts)
    assert missed == (1 if heated else 0), counts
    assert sum(good for _rows, good in counts) >= 13
    for line in open(g.status_log_path).read().splitlines():        # T, f, R, X, status, overload
        _t, f, _r, x, status, _o = map(float, line.split("\t"))
        assert x == pytest.approx(-f) or (x != x and status == -1)


# ------------------------------------------------ step scans: disk full mid-run

def _step_gui(mod, meter, folder):
    g = object.__new__(mod.CombinedGUI)
    g.save_dir, g.lcr_params = str(folder), dict(PARAMS)
    g.params = {"ls_visa": "x", "tol": 0.1, "adaptive": False, "rate": 1.0, "max_temp": 330.0,
                "approach_side": "", "auto_pid": False, "delay": 0.0, "ramp_caps": [],
                "heater_range": "high", "sensor": "A"}
    g.setpoint_floats, g.sweep_frequencies = [100.0, 110.0], [1e3, 2e3, 3e3]
    g.is_running, g._paused, g._skip_requested, g._worker_phase = True, False, False, None
    g._current_rate, g.gui_queue, g.cmd_queue = 1.0, queue.Queue(), queue.Queue()
    g._put_gui_msg = lambda kind, **kw: g.msgs.append((kind, kw))
    g.msgs, g._current_target = [], None
    g.log = lambda text: g.msgs.append(("log", {"text": text}))
    g.ls_backend = MagicMock(last_reading_status=(0, ""), last_heater_status=(0, "No error"))
    g.ls_backend.get_status.return_value = (100.0, 0.0, 5.0)
    g.ls_backend.check_overtemp.return_value = False
    g.ls_backend.shutdown.return_value = True
    g.ls_backend.prepare_loop.return_value = (          # Lakeshore 340 only
        {"input": "A"}, 1, {"max_current": 2, "sp_limit": 325.0, "max_range": 5})
    g.ls_backend.MAX_CURRENT_CODES, g.ls_backend.range_code.return_value = {}, 5
    g.ls_backend.get_heater_status.return_value = (0, "No error")
    g.lcr_backend = _backend(mod, meter)
    g._ramp_and_stabilize = lambda target, rate: (
        g._log_temperature_point(target, 0), ("stable", 1.0))[1]
    return g


@pytest.mark.parametrize("name", STEP)
def test_step_scan_goes_on_when_the_disk_is_full_for_a_while(name, clock, disk, tmp_path, monkeypatch):
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    disk.use(mod)
    meter = SimE4980A()
    g = _step_gui(mod, meter, tmp_path)
    measure = g.lcr_backend.perform_measurement

    def point(f, delay):
        disk.full = meter.points in (1, 2, 3)     # full from the 2nd to the 4th point
        return measure(f, delay)
    g.lcr_backend.perform_measurement = point
    g._hardware_worker_loop()

    text = "\n".join(kw["text"] for kind, kw in g.msgs if kind == "log")
    assert "Sequence complete." in text and "CRITICAL" not in text, text
    assert meter.points == 6
    scans = sorted(tmp_path.glob("*_FreqScan.txt"))
    assert len(scans) == 2
    for path in scans:
        lines = path.read_text(encoding="utf-8").splitlines()
        assert lines[0].startswith("# Sample: S | T_set = ")
        assert lines[1] == mod.LCR_Backend.DATA_HEADER
        assert [float(x.split("\t")[0]) for x in lines[2:]] == [1e3, 2e3, 3e3]
    raw = next(tmp_path.glob("*_TempLog.csv")).read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") == 1 + 2 + 6      # header, 2 waits, 6 points
    assert b"\r\r" not in raw
    assert len(next(tmp_path.glob("*_StabSummary.csv")).read_text().splitlines()) == 3


@pytest.mark.parametrize("name", STEP)
def test_step_scan_survives_a_power_cut_between_two_setpoints(name, clock, tmp_path, monkeypatch):
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    meter = SimE4980A()
    g = _step_gui(mod, meter, tmp_path)

    def ramp(target, rate):
        clock.offset += 1800
        if target == 110.0:
            meter.power_cycle()
        return "stable", 1800.0
    g._ramp_and_stabilize = ramp
    g._hardware_worker_loop()
    scans = sorted(tmp_path.glob("*_FreqScan.txt"))
    assert len(scans) == 2
    for path in scans:
        rows = [x.split("\t") for x in path.read_text(encoding="utf-8").splitlines()[2:]]
        assert len(rows) == 3
        for row in rows:                         # chi = X, then Rs = R
            assert [float(row[11]), float(row[12])] == [RX_REPLY[1], RX_REPLY[0]]


def _logs(g):
    return "\n".join(kw["text"] for kind, kw in g.msgs if kind == "log")


@pytest.mark.parametrize("name", STEP)
def test_step_scan_with_the_disk_full_until_the_end(name, clock, disk, tmp_path, monkeypatch):
    """No green COMPLETE; the rows stay in memory and are saved at the close."""
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    disk.use(mod)
    meter = SimE4980A()
    g = _step_gui(mod, meter, tmp_path)
    measure = g.lcr_backend.perform_measurement

    def point(f, delay):
        disk.full = meter.points >= 1
        return measure(f, delay)
    g.lcr_backend.perform_measurement = point
    g._hardware_worker_loop()
    assert meter.points == 6
    status = [kw["text"] for kind, kw in g.msgs if kind == "status"]
    assert status[-1].startswith("ROWS NOT SAVED")
    assert "still in memory" in _logs(g) and "Sweep saved" not in _logs(g)
    ask, g.root = MagicMock(return_value=False), MagicMock()
    monkeypatch.setattr(mod.messagebox, "askyesno", ask)
    g._on_closing()
    assert ask.call_count == 1 and not g.root.destroy.called
    disk.full = False
    g._on_closing()
    assert ask.call_count == 1 and g.root.destroy.called
    for path in [p for p in tmp_path.glob("*_FreqScan.txt")]:
        lines = path.read_text(encoding="utf-8").splitlines()
        assert [float(x.split("\t")[0]) for x in lines[2:]] == [1e3, 2e3, 3e3]
    assert len(next(tmp_path.glob("*_TempLog.csv")).read_text().splitlines()) == 9


@pytest.mark.parametrize("name", STEP)
def test_step_scan_writes_waiting_rows_as_soon_as_the_disk_is_back(name, clock, disk, tmp_path, monkeypatch):
    """Not only at the end of the run, days later."""
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    disk.use(mod)
    meter = SimE4980A()
    g = _step_gui(mod, meter, tmp_path)
    measure, seen = g.lcr_backend.perform_measurement, []

    def point(f, delay):
        disk.full = meter.points == 2                 # last point of the first sweep
        if meter.points == 4:
            seen.append(dict(g._keeper().waiting))
        return measure(f, delay)
    g.lcr_backend.perform_measurement = point
    g._hardware_worker_loop()
    assert seen == [{}]


@pytest.mark.parametrize("name", STEP)
def test_step_scan_watches_the_temperature_while_the_meter_is_silent(name, clock, tmp_path, monkeypatch):
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    meter = SimE4980A()
    g = _step_gui(mod, meter, tmp_path)
    measure, reads = g.lcr_backend.perform_measurement, []

    def point(f, delay):
        if meter.points == 1:
            meter.link = False
        return measure(f, delay)
    g.lcr_backend.perform_measurement = point

    def status(*_a, **_k):
        if not meter.link:
            reads.append(1)
        return (350.0 if len(reads) > 5 else 100.0), 0.0, 5.0
    g.ls_backend.get_status = status
    g.ls_backend.check_overtemp = lambda t: t >= 340.0
    g.ls_backend.last_heater_off_confirmed = True
    g._hardware_worker_loop()
    assert "KILL SWITCH" in _logs(g) and len(reads) == 6
    assert g.ls_backend.shutdown.called and meter.points == 1
    log = next(tmp_path.glob("*_TempLog.csv")).read_text().splitlines()
    assert len(log) == 1 + 1 + 1 + 5            # header, wait, 1 point, 5 in the outage


def _outage(name, tmp_path, monkeypatch, on_read):
    """The meter goes silent after the first point. on_read(n) answers the n-th
    temperature read from then on."""
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    meter, reads = SimE4980A(), []
    g = _step_gui(mod, meter, tmp_path)
    measure = g.lcr_backend.perform_measurement

    def point(f, delay):
        if meter.points == 1:
            meter.link = False
        return measure(f, delay)
    g.lcr_backend.perform_measurement = point

    def status(*_a, **_k):
        if meter.link:
            return 100.0, 0.0, 5.0
        reads.append(1)
        assert len(reads) < 500, "nobody acts on the temperature"
        return on_read(g, len(reads)), 0.0, 5.0
    g.ls_backend.get_status = status
    g.ls_backend.check_overtemp = lambda t: t >= 340.0
    g.ls_backend.last_heater_off_confirmed = True
    g._hardware_worker_loop()
    return g, meter, reads


@pytest.mark.parametrize("name", STEP)
@pytest.mark.parametrize("bad", [(2,), (1, 2, 3)], ids=["one", "three"])
def test_a_lost_temperature_read_does_not_end_the_watch(name, bad, clock, tmp_path, monkeypatch):
    def on_read(g, n):
        if n in bad:
            raise OSError("VI_ERROR_TMO")
        return 350.0 if n >= 6 else 100.0
    g, meter, reads = _outage(name, tmp_path, monkeypatch, on_read)
    assert "KILL SWITCH" in _logs(g) and len(reads) == 6 and meter.points == 1
    assert g.ls_backend.shutdown.called
    assert "during Lakeshore status read" not in _logs(g)       # no second recovery inside


@pytest.mark.parametrize("name", STEP)
def test_t_is_watched_in_a_pause_inside_a_sweep(name, clock, tmp_path, monkeypatch):
    mod = importlib.import_module(K + name)
    monkeypatch.setattr(mod, "capped_rate", lambda rate, *a, **k: (rate, None))
    meter, reads = SimE4980A(), []
    g = _step_gui(mod, meter, tmp_path)
    measure = g.lcr_backend.perform_measurement

    def point(f, delay):
        g.cmd_queue.put(("pause",))
        return measure(f, delay)
    g.lcr_backend.perform_measurement = point

    def status(*_a, **_k):
        if g._paused:
            reads.append(1)
            assert len(reads) < 200, "nobody acts on the temperature"
            if len(reads) == 2:
                raise OSError("VI_ERROR_TMO")
        return (350.0 if len(reads) > 4 else 100.0), 0.0, 5.0
    g.ls_backend.get_status = status
    g.ls_backend.check_overtemp = lambda t: t >= 340.0
    g.ls_backend.last_heater_off_confirmed = True
    g._hardware_worker_loop()
    assert "KILL SWITCH" in _logs(g) and len(reads) == 5 and meter.points == 1
    assert "PAUSED" in next(tmp_path.glob("*_TempLog.csv")).read_text()


@pytest.mark.parametrize("name", STEP)
def test_a_dead_lakeshore_in_a_pause_is_asked_every_10_s(name, clock, tmp_path, monkeypatch):
    """Not every 2 s: each try blocks Stop. Resume goes on at once."""
    mod = importlib.import_module(K + name)
    g = _step_gui(mod, SimE4980A(), tmp_path)
    tries = []

    def watch(target):
        tries.append(time.monotonic())
        if len(tries) == 4:
            g.cmd_queue.put(("resume",))
        return "lost"
    g._watch_temperature, g._paused = watch, True
    g._log_temperature_point = lambda *a, **k: None
    assert g._run_frequency_sweep(100.0, 0, 3) == 3
    assert len(tries) == 4 and all(b - a >= 10 for a, b in zip(tries, tries[1:]))


@pytest.mark.parametrize("name", STEP)
def test_t_is_read_again_right_after_the_lakeshore_was_reconnected(name, clock, tmp_path):
    mod = importlib.import_module(K + name)
    g, seen = _step_gui(mod, SimE4980A(), tmp_path), []
    g._log_temperature_point = lambda target, measuring_flag, status: seen.append(status[0])
    g.ls_backend.get_status.side_effect = [OSError("x"), (350.0, 0.0, 5.0)]
    assert g._watch_temperature(100.0) == "ok" and seen == [350.0]
    g.ls_backend.get_status.side_effect = [OSError("x"), OSError("x")]
    assert g._watch_temperature(100.0) == "lost" and seen == [350.0]


@pytest.mark.parametrize("name", STEP)
def test_a_second_click_on_close_does_not_skip_the_shutdown(name, monkeypatch):
    mod = importlib.import_module(K + name)
    g = object.__new__(mod.CombinedGUI)
    g.log, g.root, g.is_running, g.worker_thread = (lambda t: None), MagicMock(), True, MagicMock()
    g.stop_sequence = lambda reason: setattr(g, "is_running", False)
    ask = MagicMock(return_value=True)
    monkeypatch.setattr(mod.messagebox, "askyesno", ask)
    g._on_closing()
    g._on_closing()                              # the worker still switches the heater off
    assert ask.call_count == 1 and not g.root.destroy.called
    g.worker_thread.is_alive.return_value = False
    g._poll_worker_exit_then_destroy()
    assert g.root.destroy.called


@pytest.mark.parametrize("name", STEP)
def test_recovery_details(name, clock, tmp_path, monkeypatch):
    mod = importlib.import_module(K + name)

    def recover(event):
        """event happens at the T reading between the two reconnects."""
        g, order, at_meter = _step_gui(mod, SimE4980A(), tmp_path), [], []
        g.lcr_backend = MagicMock()
        g.lcr_backend.reconnect = lambda: at_meter.append(len(order))
        g.ls_backend.reconnect = lambda: order.append(1) or "LS"

        def watch(target):
            if len(order) == 2 and not at_meter:         # 1: inside the wait, 2: after it
                order.append(1)
                if event == "stop":
                    g.cmd_queue.put(("stop",))
                else:
                    return event
            return "ok"
        g._watch_temperature = watch
        return g._comm_recover("x", OSError("y")), at_meter
    # Stop while T is read: the slow meter is not tried any more
    assert recover("stop") == (False, [])
    # the Lakeshore is lost again: it comes first, then the meter
    result, at_meter = recover("lost")
    assert result is True and len(at_meter) == 1 and at_meter[0] > 3
    assert recover("end") == (False, [])
    # a Lakeshore that stays silent: never three tries without a wait
    calls = []

    def dead():
        calls.append(1)
        if len(calls) > 12:                      # back, and too warm
            g._watch_temperature = MagicMock(side_effect=mod.SoftLimitAbort("enough"))
            return "LS"
        raise OSError("no")
    g = _step_gui(mod, SimE4980A(), tmp_path)
    g.lcr_backend, times = MagicMock(), []

    def reconnect():
        times.append(time.monotonic())
        time.sleep(10)                           # a real time-out
        return dead()
    g.ls_backend.reconnect = reconnect
    monkeypatch.setattr(mod.CombinedGUI, "_put_gui_msg", lambda *a, **k: None)
    with pytest.raises(mod.SoftLimitAbort):      # ends this endless wait
        g._comm_recover("x", OSError("y"))
    assert len(times) > 5 and all(c - a >= 25 for a, c in zip(times[1:], times[3:]))


@pytest.mark.parametrize("name", STEP)
def test_t_is_read_soon_after_the_lakeshore_is_back(name, clock, tmp_path, monkeypatch):
    """Also in the middle of a 60 s wait, and before the slow meter is tried."""
    seen = {"back": None, "lost": None}

    def on_read(g, n):
        now = time.monotonic()
        seen["lost"] = seen["lost"] or now
        if now - seen["lost"] < 130:
            raise OSError("VI_ERROR_TMO")
        seen["read"] = now
        return 350.0
    make = _step_gui

    def gui(*a):
        g = make(*a)

        def reconnect():
            if time.monotonic() - seen["lost"] < 130:
                raise OSError("VI_ERROR_RSRC_NFOUND")
            return "LS"
        g.ls_backend.reconnect = reconnect
        again = g.lcr_backend.reconnect

        def slow():
            time.sleep(27)
            again()
        g.lcr_backend.reconnect = slow
        return g
    monkeypatch.setitem(globals(), "_step_gui", gui)
    g, _meter, _reads = _outage(name, tmp_path, monkeypatch, on_read)
    assert "KILL SWITCH" in _logs(g)
    assert seen["read"] - seen["lost"] - 130 < 15


@pytest.mark.parametrize("name", STEP)
def test_t_is_watched_when_both_were_lost_and_only_the_lakeshore_is_back(name, clock, tmp_path, monkeypatch):
    dead = {"ls": True, "tries": 0}

    def on_read(g, n):
        if dead["ls"]:
            raise OSError("VI_ERROR_TMO")
        return 350.0

    def reconnect():
        dead["tries"] += 1
        dead["ls"] = dead["tries"] < 4
        if dead["ls"]:
            raise OSError("VI_ERROR_RSRC_NFOUND")
        return "LS"
    make = _step_gui

    def gui(*a):
        g = make(*a)
        g.ls_backend.reconnect = reconnect
        return g
    monkeypatch.setitem(globals(), "_step_gui", gui)
    g, meter, reads = _outage(name, tmp_path, monkeypatch, on_read)
    assert "KILL SWITCH" in _logs(g) and not meter.link


@pytest.mark.parametrize("name", STEP)
def test_soft_limit_and_skip_work_while_the_meter_is_silent(name, clock, tmp_path, monkeypatch):
    g, meter, _reads = _outage(name, tmp_path, monkeypatch, lambda g, n: 335.0 if n > 3 else 100.0)
    assert "SAFETY ABORT" in _logs(g) and meter.points == 1 and "Step 2/2" not in _logs(g)

    def skip_then_return(g, n):
        if n == 3:
            g.cmd_queue.put(("skip",))
        if n == 5:                               # the sweep at the next setpoint
            g.is_running = False
        return 100.0
    g, meter, _reads = _outage(name, tmp_path, monkeypatch, skip_then_return)
    assert "Remaining sweep skipped" in _logs(g) and "Step 2/2" in _logs(g)


@pytest.mark.parametrize("name", STEP)
def test_step_scan_start_saves_the_rows_of_the_last_run(name, clock, disk, tmp_path, monkeypatch):
    mod = importlib.import_module(K + name)
    disk.use(mod)
    g = _step_gui(mod, SimE4980A(), tmp_path)
    path = str(tmp_path / "old.csv")
    disk.full = True
    g._add_csv_row(path, ["1", "2"])
    disk.full = False
    g.is_running, g.worker_thread, g.setpoint_floats = False, None, []
    g.listbox = SimpleNamespace(get=lambda *a: ["100"])
    g._validate_ls_params = lambda: {**g.params, "ramp_default_cap": 1.0, "app_rate": 0.1, "app_band": 1.0}
    g._validate_lcr_params = lambda: dict(PARAMS)
    monkeypatch.setattr(mod, "ramp_cap_for", lambda *a: 1.0)
    g.set_ui_state = MagicMock(side_effect=InterruptedError)          # far enough
    with pytest.raises(InterruptedError):
        g.start_sequence()
    assert open(path).read().split() == ["1,2"] and not g._keeper().waiting
    assert "no rows were lost" in _logs(g) or "still in memory" not in _logs(g)


@pytest.mark.parametrize("name", STEP)
def test_step_scan_timeouts(name, clock):
    """Short ones for set-up and shutdown: T is not read during them."""
    meter = SimE4980A()
    asked, query = [], meter.query
    meter.query = lambda cmd: asked.append((cmd, meter.timeout)) or query(cmd)
    lcr = _backend(importlib.import_module(K + name), meter)
    assert ("*IDN?", 15000) in asked and meter.timeout == 60000
    lcr.close_instrument()
    assert (":BIAS:VOLT?", 3000) in asked


# --------------------------------------------------------- single frequency scan

def _freq_gui(meter, **changes):
    mod = importlib.import_module(K + "Frequency_Scan_E4980A_GUI")
    g = object.__new__(mod.LCR_Freq_GUI)
    g.backend = _backend(mod, meter, **changes)
    g.data_queue, g.stop_event, g.sweep_delay = queue.Queue(), threading.Event(), 0.0
    g._active_sweep_frequencies = (1e3, 2e3, 3e3)
    g.RETRY_WAITS_S = (0.01,)
    return mod, g


def _items(g):
    out = []
    while not g.data_queue.empty():
        out.append(g.data_queue.get_nowait())
    return out


@pytest.mark.parametrize("fault", ["short reply", "no status", "link lost", "power cut"])
def test_frequency_scan_measures_the_same_point_again(fault, clock):
    meter = SimE4980A()
    _mod, g = _freq_gui(meter)
    values, seen = meter.query_ascii_values, []

    def fetch(cmd):
        seen.append(cmd)
        if len(seen) == 2:
            if fault == "short reply":
                return [1.0]
            if fault == "no status":
                return [1.0e3, -2.0]
            if fault == "power cut":
                meter.power_cycle()
            raise OSError("VI_ERROR_TMO")
        return values(cmd)
    meter.query_ascii_values = fetch
    g._sweep_loop()
    items = _items(g)
    points = [i for i in items if isinstance(i[0], float)]
    assert [p[0] for p in points] == [1e3, 2e3, 3e3]
    assert all(p[1:3] == tuple(RX_REPLY[:2]) for p in points)
    assert items[-1][0] == "DONE" and "ERROR" not in [i[0] for i in items]


def test_frequency_scan_stop_works_while_the_meter_is_silent(clock):
    meter = SimE4980A()
    _mod, g = _freq_gui(meter, dc_bias=1.0)
    meter.link = False
    worker = threading.Thread(target=g._sweep_loop, daemon=True)
    worker.start()
    deadline = time.perf_counter() + 5
    while g.data_queue.empty() and time.perf_counter() < deadline:
        pass
    g.stop_event.set()
    worker.join(5)
    assert not worker.is_alive()
    assert not {"DONE", "ERROR"} & {i[0] for i in _items(g)}


def _finalize(g):
    logs = []
    g.log, g._close_after_stop, g._stopping = logs.append, True, True
    for name in ("root", "lbl_current_freq", "start_button", "scan_button"):
        setattr(g, name, MagicMock())
    return logs


def test_frequency_scan_says_when_the_bias_may_still_be_on(clock, monkeypatch):
    meter = SimE4980A()
    mod, g = _freq_gui(meter, dc_bias=1.0)
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    logs = _finalize(g)
    meter.link = False
    g._finalize_stop("x")
    assert mod.messagebox.showwarning.call_count == 1
    assert meter.bias and any("NOT confirmed off" in t for t in logs)
    meter.link = True                              # back again: a later close gets through
    g._finalize_stop("x")
    assert not meter.bias


def test_frequency_scan_without_bias_gives_no_bias_alarm(clock):
    meter = SimE4980A()
    _mod, g = _freq_gui(meter)
    logs = _finalize(g)
    meter.link = False
    g._finalize_stop("x")
    assert not any("NOT confirmed" in t for t in logs)


def test_frequency_scan_timeouts_and_waits(clock):
    meter = SimE4980A()
    mod, g = _freq_gui(meter)
    asked, query = [], meter.query
    meter.query = lambda cmd: asked.append((cmd, meter.timeout)) or query(cmd)
    g.backend.reconnect()
    assert ("*IDN?", 15000) in asked and meter.timeout == 60000     # a 20 Hz LONG point
    g.backend.has_opt001 = True
    g.backend.close_instrument()
    assert (":BIAS:VOLT?", 3000) in asked
    assert mod.LCR_Freq_GUI.RETRY_WAITS_S == (1, 2, 5, 10, 30, 60)


def test_frequency_scan_sends_nothing_new_without_bias(clock):
    meter = SimE4980A()
    meter.clear = MagicMock(side_effect=AssertionError("not without a bias"))
    asked, query = [], meter.query
    meter.query = lambda cmd: asked.append(cmd) or query(cmd)
    _mod, g = _freq_gui(meter)
    g._sweep_loop()
    assert g.backend.close_instrument() is True
    assert ":BIAS:STAT?" not in asked and not meter.clear.called


@pytest.mark.parametrize("stuck", [False, True])
def test_frequency_scan_reads_the_bias_state_back(stuck, clock):
    meter = SimE4980A()
    _mod, g = _freq_gui(meter, dc_bias=1.0)
    meter.stuck = stuck
    assert g.backend.close_instrument() is (not stuck)


def test_frequency_scan_warns_when_the_link_is_lost_at_start(clock, monkeypatch, tmp_path):
    """The bias is on, the set-up fails: no sweep, but the warning."""
    meter = SimE4980A()
    mod, g = _freq_gui(meter)
    g.backend.close_instrument()
    box = MagicMock()
    monkeypatch.setattr(mod, "messagebox", box)
    entry = lambda v: SimpleNamespace(get=lambda: v)
    g.entries = {"sample_name": entry("S"), "ac_bias": entry("1"), "dc_bias": entry("1"),
                 "delay": entry("0")}
    g.lcr_combobox, g.aper_combobox, g.cable_len_combobox = entry("GPIB0::17::INSTR"), entry("MED"), entry("1")
    g.var_alc, g.var_corr, g.file_location_path = entry(False), entry(False), str(tmp_path)
    g.sweep_frequencies, logs = (1e3,), []
    g.log = logs.append
    write = meter.write

    def lose(cmd):
        write(cmd)
        if cmd == ":BIAS:STAT ON":
            meter.link = False
    meter.write = lose
    g.start_sweep()
    assert meter.bias and box.showwarning.call_count == 1 and box.showerror.call_count == 1
    assert any("NOT confirmed off" in t for t in logs)

    meter.link, meter.write = True, write            # the next run, without bias
    g.backend.initialize_instrument(dict(PARAMS))
    assert not meter.bias and g.backend.bias_uncertain is False
    meter.link = False
    assert g.backend.close_instrument() is True      # no false alarm


def test_frequency_scan_refused_bias_is_never_switched_on(clock):
    meter = SimE4980A()
    query = meter.query
    meter.query = lambda cmd: "0" if cmd == "*OPT?" else query(cmd)
    mod = importlib.import_module(K + "Frequency_Scan_E4980A_GUI")
    with pytest.raises(ValueError, match="Option 001"):
        _backend(mod, meter, dc_bias=1.0)
    assert ":BIAS:STAT ON" not in meter.log


def test_frequency_scan_stop_during_a_reconnect_takes_no_more_points(clock):
    meter = SimE4980A()
    _mod, g = _freq_gui(meter)
    meter.replies = [[1.0]]
    again = g.backend.reconnect

    def reconnect():
        again()
        g.stop_event.set()
    g.backend.reconnect = reconnect
    g._sweep_loop()
    assert meter.points == 1 and [i[0] for i in _items(g)] == ["LOG"]


def test_frequency_scan_retries_reach_the_log(clock):
    meter = SimE4980A()
    _mod, g = _freq_gui(meter)
    logs = _finalize(g)
    g.is_running, g.data_filepath = True, "x"
    meter.replies = [[1.0]]
    g._process_sweep_point = g._update_sweep_plot = lambda *a: None
    g._handle_sweep_completion = lambda: None
    g._sweep_loop()
    g._poll_queue()
    assert any("no reading at 1000 Hz" in t for t in logs)
    assert any("set up again" in t for t in logs)
    g.data_queue.put(("LOG", "last words", None, None, None))        # Stop came first
    g._finalize_stop("x")
    assert "last words" in logs


@pytest.mark.parametrize("name", ["CV_KE4980A_GUI", "Instrument_Control.CV_KE4980A_Simple_Instrument_Control"])
def test_cv_after_a_long_hold(name, clock):
    mod = importlib.import_module(K + name)
    link, mode = object.__new__(mod.E4980ALink), ["RX"]
    link.write = lambda cmd: None
    link.query = lambda cmd: mode[0] if cmd == ":FUNC:IMP?" else "1"
    reply = [1.0e3, -2.0e5, 0.0]
    link.query_floats = lambda cmd: list(reply)
    assert link.trigger_and_fetch() == (1.0e3, -2.0e5, 0)
    clock.offset += 15
    assert link.trigger_and_fetch() == (1.0e3, -2.0e5, 0)
    mode[0] = "CPD"
    assert link.trigger_and_fetch() == (1.0e3, -2.0e5, 0)        # not asked in a normal sweep
    clock.offset += 15
    with pytest.raises(mod.BusError, match="CPD"):
        link.trigger_and_fetch()
    mode[0], reply[:] = "RX", [1.0, 2.0]
    with pytest.raises(mod.BusError):
        link.trigger_and_fetch()


@pytest.mark.parametrize("name", STEP)
def test_failed_set_up_switches_the_bias_off_with_a_short_timeout(name, clock):
    """T is not watched meanwhile."""
    meter, seen = SimE4980A(), []
    write = meter.write

    def lose(cmd):
        if cmd == ":BIAS:STAT OFF":
            seen.append(meter.timeout)
        if cmd == ":FORM ASC":
            raise OSError("VI_ERROR_TMO")
        write(cmd)
    meter.write = lose
    with pytest.raises(OSError):
        _backend(importlib.import_module(K + name), meter)
    assert seen == [3000]


def test_correction_refuses_a_reply_without_a_status(clock):
    mod = importlib.import_module(K + "Correction_OpenShort_E4980A_GUI")
    be = object.__new__(mod.E4980A_CorrectionBackend)
    be._w, be._q = (lambda cmd: None), (lambda cmd: "1.0,-2.0")
    with pytest.raises(ValueError):
        be.measure("CPG", 1e5)
    be._q = lambda cmd: "+1.0E+00,-2.0E+00,+0"
    assert be.measure("CPG", 1e5) == (1.0, -2.0, 0)


def test_frequency_scan_start_saves_the_rows_of_the_last_sweep(clock, disk, tmp_path):
    mod, g = _freq_gui(SimE4980A())
    disk.use(mod)
    g.log, g._close_after_stop = (lambda t: None), True
    path = str(tmp_path / "f.txt")
    disk.full = True
    g._keeper().append(path, "1\n")
    disk.full = False
    g.lcr_combobox = SimpleNamespace(get=MagicMock(side_effect=KeyboardInterrupt))     # far enough
    with pytest.raises(KeyboardInterrupt):
        g.start_sweep()
    assert open(path).read() == "1\n" and g._close_after_stop is False


def test_frequency_scan_closed_during_a_sweep_asks_before_rows_are_lost(clock, disk, tmp_path, monkeypatch):
    mod, g = _freq_gui(SimE4980A())
    disk.use(mod)
    box = MagicMock()
    box.askyesno.return_value = False
    monkeypatch.setattr(mod, "messagebox", box)
    _finalize(g)                                 # closes after the stop
    disk.full = True
    g._keeper().append(str(tmp_path / "f.txt"), "1\n")
    g._finalize_stop("x")
    assert box.askyesno.call_count == 1 and not g.root.destroy.called


@pytest.mark.parametrize("name", STEP)
def test_step_scan_row_messages_reach_the_console(name):
    """The queue is not read before Start and after the end of a run."""
    mod = importlib.import_module(K + name)
    g, shown, queued = object.__new__(mod.CombinedGUI), [], []
    g.log = shown.append
    g._put_gui_msg = lambda kind, text: queued.append(text)
    g._log_rows("main")
    worker = threading.Thread(target=g._log_rows, args=("worker",))
    worker.start()
    worker.join()
    assert shown == ["main"] and queued == ["worker"]


def test_frequency_scan_clears_old_replies_before_the_bias_is_read_back(clock):
    meter = SimE4980A()
    meter.clear = MagicMock()
    _mod, g = _freq_gui(meter, dc_bias=1.0)
    assert g.backend.close_instrument() is True and meter.clear.call_count == 1


def test_frequency_scan_keeps_rows_until_the_disk_is_back(clock, disk, tmp_path, monkeypatch):
    mod, g = _freq_gui(SimE4980A())
    disk.use(mod)
    box = MagicMock()
    box.askyesno.return_value = False
    monkeypatch.setattr(mod, "messagebox", box)
    logs, path = _finalize(g), str(tmp_path / "f.txt")
    g._close_after_stop = False
    disk.full = True
    g._keeper().append(path, "1\n")
    g._keeper().append(path, "2\n")
    g._finalize_stop("done")
    assert box.showwarning.call_count == 1 and any("2 line(s)" in t for t in logs)
    g.is_running = False
    g._on_closing()
    assert box.askyesno.called and not g.root.destroy.called
    disk.full = False
    g._on_closing()
    assert g.root.destroy.called and open(path).read() == "1\n2\n"


@pytest.mark.parametrize("name", ["CV_KE4980A_GUI", "Instrument_Control.CV_KE4980A_Simple_Instrument_Control"])
@pytest.mark.parametrize("fault", ["measure", "monitors", "restart in the ladder pause"])
def test_cv_settles_again_after_a_reconnect(name, fault, clock, monkeypatch, tmp_path):
    """The meter is set up again with the bias just put back: the sample needs
    the same delay as at every other point before it is measured."""
    import cv_ke4980a_test_support as cv
    mod = importlib.import_module(K + name)
    events, state = [], {"mode": "CPD", "n": 0}
    monkeypatch.setattr(time, "perf_counter", time.monotonic)      # the program waits with it

    class Meter(cv.FakeE4980A):
        def write(self, cmd):
            super().write(cmd)
            if cmd.startswith("*RST"):
                state["mode"], state["measured"] = "CPD", False
            elif cmd == ":FUNC:IMP RX":
                state["mode"] = "RX"
            elif cmd == ":TRIG:IMM":
                state["measured"] = True
            if cmd.startswith((":FREQ", ":BIAS:VOLT", ":TRIG:IMM")):
                events.append((time.monotonic(), cmd))

        def query(self, cmd):
            if cmd == ":FUNC:IMP?":
                return state["mode"]
            if cmd.startswith(":FETC:SMON"):
                state["early"] = state.get("early") or not state["measured"]
            if cmd == {"measure": ":FETC?", "monitors": ":FETC:SMON:VDC?"}.get(fault):
                state["n"] += 1
                if state["n"] == 3:
                    raise OSError("VI_ERROR_TMO")
            return super().query(cmd)

    meter = Meter()
    p = mod.validate_params(cv.base_params(str(tmp_path), delay=3.0, shape=mod.SHAPE_LADDER,
                                           ladder="0.5, 1", ladder_pause=60.0))
    link = cv.make_link(mod, meter)
    link.sleep = time.sleep
    worker = mod.CVWorker(p, link, threading.Event(), queue.Queue(), sleep=time.sleep)
    if fault.startswith("restart"):
        log_event = worker.log_event

        def cut(text):
            if text.startswith("LADDER_PAUSE"):
                state["mode"] = "CPD"
            log_event(text)
        worker.log_event = cut
    worker.run()
    assert not state["early"], "monitors read before a measurement"
    changed, points = 0.0, 0
    for t, cmd in events:
        if cmd == ":TRIG:IMM":
            assert t - changed >= 2.99, f"measured {t - changed:g} s after the last change"
            points += 1
        else:
            changed = t
    log = open(worker.log_path).read()
    assert log.count("RECONNECT") == 1 and "error" not in log.splitlines()[-1]
    header, columns, rows, _ = cv.read_data_file(os.path.join(str(tmp_path), worker.files[0]))
    assert len(rows) == len(p["waveform"]) and points >= len(rows)


@pytest.mark.parametrize("outage_s", [60, 3600])
@pytest.mark.parametrize("name", PPMS[3:])
def test_ppms_t_scan_reads_t_again_after_an_outage(name, outage_s, clock, tmp_path):
    """The PPMS goes on warming while the meter is silent (2 K/min: 120 K in an
    hour). The first point after it belongs to the temperature of now."""
    import test_ppms_high_fixes as ppms
    mod, t0 = importlib.import_module(K + name), time.time()
    g = ppms._make_master_worker(mod, str(tmp_path), segments=[(9999.0, 50.0, 50.0)], freqs=(1e3, 1e4))
    g.cfg.update(top_temp=400.0, warm_rate=2.0, top_hold_s=60.0, top_arm_off=10.0,
                 fall_k=1.0, base_temp=10.0)
    lost, points, reads = [None], [], []

    def true_t():
        return 100.0 + (time.time() - t0) * 2.0 / 60.0

    def measure(freq, delay):
        time.sleep(1.0)
        if len(points) == 5 and lost[0] is None:
            lost[0] = time.time()
        if lost[0] is not None and time.time() < lost[0] + outage_s:
            raise OSError("VI_ERROR_TMO")
        points.append(freq)
        if len(points) == 12:
            g.is_running = False
        return true_t(), -2.0e5, 0            # R tells the true temperature

    def reconnect():
        if time.time() < lost[0] + outage_s:
            raise OSError("VI_ERROR_TMO")
    g.lcr_backend = SimpleNamespace(perform_measurement=measure, reconnect=reconnect)
    g.thermo_backend = SimpleNamespace(get_temperature=lambda ch: reads.append(1) or true_t())
    run = {"label": "Warm_Run1", "field": 0.0}
    g.protocol_phases = [{"kind": "TSCAN", "run": run, "expected_s": 0.0}]
    g._phase_banner = lambda idx: "P1"
    g._phase_tscan(0, g.protocol_phases[0])
    folder = next(d for d in tmp_path.iterdir() if d.is_dir())
    rows = []
    for path in sorted(folder.glob("*Hz.txt")):
        lines = path.read_text().splitlines()
        col = lines[0].split("\t").index("R(Rs)")
        rows += [(float(x.split("\t")[0]), float(x.split("\t")[col])) for x in lines[1:]]
    assert len(rows) == 12                    # no point lost, none twice
    assert max(abs(t - true) for t, true in rows) < 0.2, rows
    assert len(reads) <= 12 + 2               # only the outage costs extra readings


@pytest.mark.parametrize("bad_s, saved", [(0, "right"), (30, "right"), (90, "nan")])
@pytest.mark.parametrize("name", PPMS)
def test_ppms_row_never_gets_an_old_temperature(name, bad_s, saved, clock, tmp_path):
    """1 h without a thermometer, then refused readings (0 K) for bad_s."""
    mod = importlib.import_module(K + name)
    g = object.__new__(getattr(mod, "PPMSMasterGUI", None) or mod.PPMSSyncGUI)
    g.is_running, g._paused, g._worker_phase = True, False, "SCAN"
    g.params, g.start_time, g.tlog_path = {"channel": "A"}, time.time(), "T"
    g._write_or_buffer = lambda *a: None
    g._put_gui_msg = lambda *a, **k: None
    g.cmd_queue = queue.Queue()
    now, once, reads = [100.0], [], []
    g.thermo_backend = SimpleNamespace(
        get_temperature=lambda ch, retries=2: reads.append(1) or (once.pop() if once else now[0]))

    def row():
        return g._row_temp(g._log_temperature_point(100.0, 1), 100.0)
    assert row() == 100.0
    once.append(145.0)                        # one false reading: as before, the last valid one
    assert row() == 100.0
    now[0] = 0.0
    clock.offset += 50
    assert row() == 100.0                     # refused, but the last one is recent
    clock.offset += 3600
    if bad_s:
        reads.clear()
        assert row() != row()                 # NaN, never the 100 K of an hour ago
        if "CC34" not in name:                # (which repeats a bad reading itself)
            assert len(reads) == 2            # a dead sensor does not slow the sweep
        clock.offset += bad_s
    now[0] = 0.0 if saved == "nan" else 220.0
    got = row()
    assert got != got if saved == "nan" else got == 220.0


@pytest.mark.parametrize("step_k", [10.0, 60.0])
@pytest.mark.parametrize("silent", ["meter", "thermometer"])
@pytest.mark.parametrize("name", PPMS)
def test_ppms_f_scan_has_the_temperature_of_now_after_an_outage(name, silent, step_k, clock, tmp_path):
    """The PPMS moved on meanwhile; the glitch filter refuses the first reading
    after a large step. A point measured before the thermometer went silent
    gets no temperature: the one after the wait is not its own."""
    import test_ppms_high_fixes as ppms
    mod = importlib.import_module(K + name)
    cls = getattr(mod, "PPMSMasterGUI", None) or mod.PPMSSyncGUI
    g = ppms._make_master_worker(SimpleNamespace(PPMSMasterGUI=cls), str(tmp_path), segments=[])
    g.fscan_dir, g.sweep_frequencies = str(tmp_path), [1e3, 2e3, 3e3, 4e3]
    now, points, rows = [100.0], [], []
    g._last_temp = 100.0

    def measure(freq, delay):
        if silent == "meter" and len(points) == 2 and now[0] == 100.0:
            now[0] += step_k
            clock.offset += 1800
            raise OSError("VI_ERROR_TMO")
        points.append(freq)
        return 1e3, -2e5, 0
    g.lcr_backend = SimpleNamespace(perform_measurement=measure, reconnect=lambda: None,
                                    DATA_HEADER="f")

    def read(ch, retries=2):
        if silent == "thermometer" and len(points) == 3 and now[0] == 100.0:
            now[0] += step_k
            clock.offset += 1800
            raise OSError("VI_ERROR_TMO")
        return now[0]
    g.thermo_backend = SimpleNamespace(get_temperature=read, reconnect=lambda: None)
    g._write_or_buffer = lambda path, text: rows.append(text) if path.endswith("_FreqScan.txt") else None
    median_of = []
    g._finalize_scan_header = lambda path, target, temps, stamp: median_of.extend(temps)
    drifted = g._run_frequency_sweep(100.0, 0, 4)[2]
    data = [[float(v) for v in r.split("\t")] for r in rows if r[:1].isdigit()]
    new = 100.0 + step_k
    third = float("nan") if silent == "thermometer" else new
    assert [r[0] for r in data] == [1e3, 2e3, 3e3, 4e3]
    assert [r[-1] for r in data] == pytest.approx([100.0, 100.0, third, new], nan_ok=True)
    assert median_of == [100.0, 100.0, new, new] and drifted


# --------------------------------------------------------------- field step scan

def _field_scan(tmp_path, meter, on_fetch=lambda n: None):
    mod = importlib.import_module(K + "Field_Step_Freq_Scan_E4980A_GUI")
    g = object.__new__(mod.FieldStepFreqScanGUI)
    query, n = meter.query, []

    def ask(cmd):
        if cmd == ":FETC?":
            n.append(cmd)
            on_fetch(len(n))
            return "+1.0E+03,-2.0E+05,+0"
        return query(cmd)
    meter.query = ask
    g.logs, g.posts = [], []
    g.log, g._post = g.logs.append, lambda *a: g.posts.append(a)
    g.stop_event, g.thermo = threading.Event(), None
    g._w_read_T_tolerant = lambda: (None, "")
    g.lcr = mod.LCR_Backend()
    g.lcr.rm = SimpleNamespace(open_resource=lambda *a, **k: meter)
    job = {"params": dict(PARAMS), "frequencies": [1e3, 2e3, 3e3, 4e3], "field_oe": 0.0,
           "field_idx": 0, "t_nominal": 100.0, "sample": "S", "run_index": 1,
           "save_dir": str(tmp_path), "thermo_kind": "none", "thermo_channel": "A"}
    return mod, g, job


def _field_rows(path):
    return [float(x.split()[0]) for x in open(path).read().splitlines() if x[:1].isdigit()]


@pytest.mark.parametrize("back", [True, False], ids=["disk_back", "stays_full"])
def test_field_scan_keeps_every_row_when_the_disk_is_full(back, clock, disk, tmp_path, monkeypatch):
    def on_fetch(n):
        disk.full = n >= 2 and not (back and n == 4)
    mod, g, job = _field_scan(tmp_path, SimE4980A(), on_fetch)
    disk.use(mod)
    g._w_measure(job)
    done = [p[1] for p in g.posts if p[0] == "scan_done"][0]
    assert done["points"] == 4 and done["unsaved"] is (not back)
    if not back:
        assert any("3 line(s)" in t and "still in memory" in t for t in g.logs)
        assert not list(tmp_path.glob("*.tmp"))
        ask, g.root = MagicMock(return_value=False), MagicMock()
        monkeypatch.setattr(mod.messagebox, "askyesno", ask)
        g.is_running, g.worker = False, MagicMock()
        g.worker.is_alive.return_value = False
        g._worker_quit, g.cmd_queue, g._close_requested = threading.Event(), queue.Queue(), False
        g._on_closing()                          # No: the window goes on working
        assert ask.called and not g.root.destroy.called
        assert not g._close_requested and not g._worker_quit.is_set() and g.cmd_queue.empty()
        disk.full = False
        g._on_closing()
        assert g.root.destroy.called and ask.call_count == 1
    assert _field_rows(done["file"]) == [1e3, 2e3, 3e3, 4e3]


def test_field_scan_no_row_twice_when_the_window_saves_at_the_same_time(clock, disk, tmp_path, monkeypatch):
    def on_fetch(n):
        disk.full = n >= 2
    mod, g, job = _field_scan(tmp_path, SimE4980A(), on_fetch)
    disk.use(mod)
    keeper, replace, window = g._keeper(), os.replace, []
    save = keeper._save_bytes

    def slow_save(path, data):
        if len(window) > 1 and threading.current_thread() is not threading.main_thread():
            window[1].set()                      # the window has the rows, not yet written
            window[0].wait(0.5)
        save(path, data)
    keeper._save_bytes = slow_save

    def move(src, dst):
        replace(src, dst)
        window[0].set()
    monkeypatch.setattr(mod.os, "replace", move)
    window += [threading.Event(), threading.Event()]
    header = mod.build_header_lines
    calls = []

    def build(info):
        calls.append(1)
        if len(calls) == 2:                      # the finished file is written now
            disk.full = False
            saver = threading.Thread(target=g._finish_rows)
            saver.start()
            window[1].wait(5)
            window.append(saver)
        return header(info)
    monkeypatch.setattr(mod, "build_header_lines", build)
    g._w_measure(job)
    window[2].join(5)
    done = [p[1] for p in g.posts if p[0] == "scan_done"][0]
    assert _field_rows(done["file"]) == [1e3, 2e3, 3e3, 4e3] and not keeper.waiting


def test_field_scan_measure_saves_the_rows_of_the_last_scan(clock, disk, tmp_path):
    mod, g, job = _field_scan(tmp_path, SimE4980A())
    disk.use(mod)
    path = str(tmp_path / "old.txt")
    disk.full = True
    g._keeper().append(path, "1\n")
    disk.full = False
    g._w_measure(job)
    assert open(path).read() == "1\n"


def test_field_scan_close_during_a_scan_asks_until_saved_or_given_up(clock, disk, tmp_path, monkeypatch):
    mod, g, _job = _field_scan(tmp_path, SimE4980A())
    disk.use(mod)
    disk.full = True
    g._keeper().append(str(tmp_path / "a.txt"), "1\n")
    g.root, g.worker = MagicMock(), MagicMock()
    g.worker.is_alive.return_value = False
    g._set_status, g._events, g._plot_dirty = MagicMock(), queue.Queue(), False
    ask = MagicMock(return_value=False)
    monkeypatch.setattr(mod.messagebox, "askyesno", ask)
    g.is_running, g.stop_event, g._worker_quit = True, threading.Event(), threading.Event()
    g._close_requested, g.cmd_queue = True, queue.Queue()
    g._poll_worker_exit_then_destroy()                   # No: asked again later, not at once
    assert ask.call_count == 1 and not g.root.destroy.called
    wait_ms, again = g.root.after.call_args.args
    assert wait_ms == 20000 and "ROWS NOT SAVED" in g._set_status.call_args.args[0]
    g._drain_events()                                    # the log goes on meanwhile
    assert g.root.after.call_args.args[1] == g._drain_events
    g._on_closing()                                      # a second click changes nothing
    assert ask.call_count == 1 and g.cmd_queue.empty()
    disk.full = False
    again()
    assert ask.call_count == 1 and g.root.destroy.called
    assert (tmp_path / "a.txt").read_text() == "1\n"


@pytest.mark.parametrize("name", STEP + ["Field_Step_Freq_Scan_E4980A_GUI", "Frequency_Scan_E4980A_GUI"])
def test_a_row_added_while_the_window_saves_is_not_lost(name, disk, tmp_path):
    """The window is closed while the worker still hangs in a meter reading."""
    mod = importlib.import_module(K + name)
    disk.use(mod)
    g = object.__new__(next(getattr(mod, c) for c in ("CombinedGUI", "FieldStepFreqScanGUI", "LCR_Freq_GUI")
                            if hasattr(mod, c)))
    g.log = lambda text: None
    g._put_gui_msg = lambda *a, **k: None
    path, other = str(tmp_path / "a.txt"), str(tmp_path / "b.txt")
    disk.full = True
    keeper = g._keeper()
    keeper.append(path, "1\n")
    worker = threading.Thread(target=lambda: [keeper.append(path, "2\n"), keeper.append(other, "3\n")])
    finish = keeper.finish

    def slow_finish():
        worker.start()
        worker.join(0.3)                                 # it would get in here
        finish()
    keeper.finish = slow_finish
    assert g._finish_rows() is False
    worker.join(5)
    keeper.finish = finish
    disk.full = False
    assert g._finish_rows() is True
    assert open(path).read() == "1\n2\n" and open(other).read() == "3\n"


def test_field_scan_does_not_move_on_with_unsaved_rows(tmp_path):
    mod, g, _job = _field_scan(tmp_path, SimE4980A())
    for name in ("_finish_run_ui", "table", "ax_cp", "_render_field_list", "_beep", "_set_status"):
        setattr(g, name, MagicMock())
    g.run_counts, g.records, g.current_idx, g.fields = {}, [], 0, [0.0, 10.0]
    g.var_auto_advance = SimpleNamespace(get=lambda: True)
    rec = {"field": 0.0, "field_idx": 0, "t_nominal": 100.0, "t_start": None, "t_end": None,
           "file": "x", "status": "complete", "points": 4}
    g._on_scan_finished({**rec, "unsaved": True})
    assert g.current_idx == 0 and "ROWS NOT SAVED" in g._set_status.call_args.args[0]
    g._on_scan_finished({**rec, "unsaved": False})
    assert g.current_idx == 1


def test_field_scan_open_in_excel_gives_one_complete_second_file(clock, tmp_path, monkeypatch):
    mod, g, job = _field_scan(tmp_path, SimE4980A())
    save, replace = mod.RowKeeper._save_bytes, os.replace

    def locked(path):
        return "_RESCUED_" not in str(path)

    def save_bytes(path, data):
        if locked(path):
            raise PermissionError("open in Excel")
        save(path, data)

    def move(src, dst):
        if locked(dst):
            raise PermissionError("open in Excel")
        replace(src, dst)
    monkeypatch.setattr(mod.RowKeeper, "_save_bytes", staticmethod(save_bytes))
    monkeypatch.setattr(mod.os, "replace", move)
    g._w_measure(job)
    rescued = list(tmp_path.glob("*_RESCUED_*"))
    assert len(rescued) == 1 and len(list(tmp_path.iterdir())) == 2
    assert _field_rows(rescued[0]) == [1e3, 2e3, 3e3, 4e3]
    assert "Status: complete" in rescued[0].read_text()          # the finished header
    assert not g._keeper().waiting
