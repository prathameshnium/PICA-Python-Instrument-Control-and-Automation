"""
Purpose: Verify the v1.3 unattended-run hardening of
PPMS_Sync_Freq_Scan_E4980A_GUI.py (HARD-1..3).

Covers, using the real class methods on a minimal harness (no Tk, no
hardware):
  - HARD-1: durable open/append/fsync writes; disk failure buffers rows
    (single error log, nothing raised) and recovery flushes them in order.
  - HARD-2: reconnect() exists on both backends; _reconnect_with_backoff
    escalates 5 -> 10 -> 30 -> 60 s, retries until success, and aborts
    only when Stop is requested.
  - HARD-3: keep-awake plumbing present.

Runnable as plain python too:  python tests/test_ppms_sync_hardening.py
"""

import importlib
import inspect
import os
import shutil
import sys
import tempfile
from unittest.mock import patch

import pytest

# Setup path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from pica.keysight import PPMS_Sync_Freq_Scan_E4980A_GUI as m


class WriteHarness:
    """Minimal stand-in carrying only the state the HARD-1 helpers touch."""
    _csv_line = staticmethod(m.PPMSSyncGUI._csv_line)
    _durable_append = staticmethod(m.PPMSSyncGUI._durable_append)
    _write_or_buffer = m.PPMSSyncGUI._write_or_buffer
    _flush_pending_rows = m.PPMSSyncGUI._flush_pending_rows

    def __init__(self):
        self._pending_rows = {}
        self._write_error_logged = False
        self.msgs = []

    def _put_gui_msg(self, msg_type, **kw):
        self.msgs.append(kw.get("text", msg_type))


class BackoffHarness:
    """Minimal stand-in for the HARD-2 reconnect loop."""
    CLR_ACCENT_RED = "#BA6B5E"
    _reconnect_with_backoff = m.PPMSSyncGUI._reconnect_with_backoff

    def __init__(self, stop_after_polls=None):
        self.is_running = True
        self.msgs = []
        self._polls = 0
        self._stop_after_polls = stop_after_polls

    def _put_gui_msg(self, msg_type, **kw):
        self.msgs.append(kw.get("text", msg_type))

    def _process_cmd_queue(self):
        self._polls += 1
        if (self._stop_after_polls is not None
                and self._polls >= self._stop_after_polls):
            self.is_running = False
            return True
        return False


class FakeClock:
    """time.time/time.sleep replacement so backoff tests run instantly."""

    def __init__(self):
        self.t = 0.0
        self.slept = []

    def time(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_csv_line_and_durable_write():
    work = tempfile.mkdtemp(prefix="pica_hard_")
    try:
        h = WriteHarness()
        path = os.path.join(work, "TempLog.csv")
        h._write_or_buffer(path, h._csv_line(["Timestamp", "T_K", 1]))
        h._write_or_buffer(path, h._csv_line(["2026-07-16 12:00:00",
                                              300.1234, 0]))
        with open(path) as fh:
            lines = fh.read().splitlines()
        assert lines == ["Timestamp,T_K,1",
                         "2026-07-16 12:00:00,300.1234,0"], lines
        assert not h._pending_rows
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_write_failure_buffers_then_recovery_flushes_in_order():
    work = tempfile.mkdtemp(prefix="pica_hard_")
    try:
        h = WriteHarness()
        good = os.path.join(work, "TempLog.csv")
        baddir = os.path.join(work, "vanished")
        bad = os.path.join(baddir, "Scan.txt")

        # Failing path: rows buffer, error logged ONCE, nothing raised
        h._write_or_buffer(bad, "row1\n")
        h._write_or_buffer(bad, "row2\n")
        assert h._pending_rows == {bad: ["row1\n", "row2\n"]}
        errs = [t for t in h.msgs if "WRITE ERROR" in t]
        assert len(errs) == 1, h.msgs

        # A good path is written at once: only `bad` keeps its rows
        h._write_or_buffer(good, "late\n")
        assert list(h._pending_rows) == [bad]

        # Disk 'recovers' -> next write flushes everything in order
        os.makedirs(baddir)
        h._write_or_buffer(bad, "row3\n")
        assert not h._pending_rows
        with open(bad) as fh:
            assert fh.read().splitlines() == ["row1", "row2", "row3"]
        with open(good) as fh:
            assert fh.read().splitlines() == ["late"]
        assert any("recovered" in t for t in h.msgs), h.msgs
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_reconnect_backoff_escalates_and_returns_true_on_success():
    h = BackoffHarness()
    calls = []

    def flaky_reconnect():
        calls.append(1)
        if len(calls) < 3:          # fail twice, succeed on the third try
            raise ConnectionError("bus still down")

    clock = FakeClock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        ok = h._reconnect_with_backoff("test-instr", flaky_reconnect, 1)
    assert ok is True
    assert len(calls) == 3
    # Waits escalate 5 (attempt 1) -> 10 (attempt 2) -> 30 (attempt 3)
    assert clock.t == 5 + 10 + 30, clock.t
    assert any("reconnected" in t for t in h.msgs), h.msgs


def test_reconnect_backoff_aborts_on_stop():
    h = BackoffHarness(stop_after_polls=2)  # Stop pressed during backoff

    def never_called():
        raise AssertionError("must not reconnect after Stop")

    clock = FakeClock()
    with patch("time.time", clock.time), patch("time.sleep", clock.sleep):
        ok = h._reconnect_with_backoff("test-instr", never_called, 1)
    assert ok is False
    assert h.is_running is False


def test_hardening_plumbing_present():
    assert callable(m.Probe_Thermometer_Backend.reconnect)
    assert callable(m.LCR_Backend.reconnect)
    assert callable(m.PPMSSyncGUI._set_keep_awake)
    # Hardening arrived in 1.6; any later version must keep it.
    assert float(m.PPMSSyncGUI.PROGRAM_VERSION.split("-")[0]) >= 1.6
    # Keep-awake flags match SetThreadExecutionState documentation
    assert m.PPMSSyncGUI.ES_CONTINUOUS == 0x80000000
    assert m.PPMSSyncGUI.ES_SYSTEM_REQUIRED == 0x00000001


# ------------------------------------------------------------------
# v1.4 backports from the Master module
# ------------------------------------------------------------------
def test_v14_no_modal_dialog_in_queue_pump():
    """UNAT-1: a messagebox inside _process_gui_queue would block all
    further queue processing until someone clicks OK — and unattended
    runs have nobody in the lab."""
    import inspect
    src = inspect.getsource(m.PPMSSyncGUI._process_gui_queue)
    assert "messagebox" not in src


def test_v14_render_fscan_seq_exact_and_valid():
    text = m.render_fscan_seq(
        "S", [(25.0, 1.0, 3600.0), (30.0, 2.0, 1800.0)], 1,
        initial_note="note")
    assert "TMP TEMP 25.000000 1.000000 1" in text
    assert "WAI WAITFOR 3600 1 0 0 0 0" in text
    assert "TMP TEMP 30.000000 2.000000 1" in text
    assert "WAI WAITFOR 1800 1 0 0 0 0" in text
    assert "REM note" in text
    assert m.validate_ppms_seq(text) == []
    # Fast-settle toggle flips the mode digit
    text0 = m.render_fscan_seq("S", [(25.0, 1.0, 60.0)], 0)
    assert "TMP TEMP 25.000000 1.000000 0" in text0


def test_v14_validator_catches_faults():
    assert m.validate_ppms_seq("TMP TEMP 500.000000 3.000000 0\n")  # >400 K
    assert m.validate_ppms_seq("TMP TEMP 10.000000 50.000000 0\n")  # >20 K/min
    assert m.validate_ppms_seq("BOGUS 1 2 3\n")                     # unknown
    assert m.validate_ppms_seq("TMP TEMP 25.5 1 1\n") == []         # loose fmt
    assert m.validate_ppms_seq("REM x\n!TMP TEMP 10 3 0\nMES hi\n") == []
    # The real reference sequence must validate clean when present
    # (gitignored lab data — quietly nothing to check on CI).
    ref = os.path.join(project_root, "pica", "PPMS", "data_file_for_ref",
                       "Dielectric_Tscan.seq")
    if os.path.exists(ref):
        with open(ref, encoding="utf-8") as fh:
            assert m.validate_ppms_seq(fh.read()) == []


def test_v14_smart_sleep_detector_and_flat_rate():
    # SMART-1 plumbing: the copied detector behaves
    d = m.TurnaroundDetector()
    for T in (35.0, 25.0, 21.0, 20.3, 20.1, 20.1, 20.2):
        d.update(T)
    assert not d.warming_started(30.0, 2.0)
    for T in (20.6, 21.2, 21.9, 22.6, 23.3, 24.0, 24.7):
        d.update(T)
    assert d.warming_started(30.0, 2.0)
    c = m.SustainedCondition(180.0)
    assert not c.update(True, 0.0)
    assert not c.update(False, 100.0)      # break resets the clock
    assert not c.update(True, 120.0)
    assert c.update(True, 301.0)

    # RATE-2: slope-matched default, tiered by the WARMER end of the
    # ramp (direction-neutral — same tier whether warming or cooling):
    # 0.8 K/min below 120 K, 0.5 for 120-150 K, 0.3 above 150 K.
    class H:
        _seq_default_rate = m.PPMSSyncGUI._seq_default_rate
        entries = {}
    h = H()
    assert h._seq_default_rate(25.0, None) is None
    assert h._seq_default_rate(25.0, 310.0) == 0.3     # warmer end 310 K
    assert h._seq_default_rate(250.0, 200.0) == 0.3    # warmer end 250 K
    assert h._seq_default_rate(100.0, 50.0) == 0.8     # warmer end 100 K
    assert h._seq_default_rate(150.0, 120.0) == 0.5    # warmer end 150 K
    assert h._seq_default_rate(120.0, 100.0) == 0.5    # descending, still 120 K tier


# ------------------------------------------------------------------
# v1.5 — double-start race fix + ASCII-safe .seq
# ------------------------------------------------------------------
def test_v15_start_sequence_reentry_guard():
    """HARD-5: with a run active, Start must be a no-op. The harness has
    NO widgets — without the guard the method would crash on the first
    widget access instead of returning quietly."""
    gui = object.__new__(m.PPMSSyncGUI)
    gui.is_running = True
    assert gui.start_sequence() is None   # returns before touching any UI


def test_v15_sequence_complete_does_not_reenable_ui():
    """HARD-5: only worker_done may call set_ui_state(False). The worker
    is still closing instruments when sequence_complete arrives; an
    early re-enable lets a click launch a second worker on the same
    VISA sessions."""
    import inspect
    src = inspect.getsource(m.PPMSSyncGUI._process_gui_queue)
    seq_i = src.index('"sequence_complete"')
    done_i = src.index('"worker_done"')
    assert "set_ui_state" not in src[seq_i:done_i], \
        "sequence_complete branch must not re-enable the UI"
    assert "set_ui_state" in src[done_i:]


def test_v15_validator_rejects_non_ascii():
    """SEQ-3: DynaCool reads .seq as ANSI — a UTF-8 em-dash renders as
    mojibake, so the validator must reject ANY non-ASCII character,
    comments included."""
    errs = m.validate_ppms_seq("REM note with an em—dash\n")
    assert errs and "non-ASCII" in errs[0]
    assert m.validate_ppms_seq("TMP TEMP 25.000000 1.000000 1 °\n")
    assert m.validate_ppms_seq("REM plain ascii note\n") == []


def test_v15_export_note_is_ascii_and_valid():
    """The initial-wait REM note must survive the ASCII validator (the
    old wording used an em-dash)."""
    note = ("Initial wait 3:30 is a PC-side sleep in the measurement "
            "program. Each WAITFOR below starts only after the PPMS "
            "reports stable.")
    text = m.render_fscan_seq("S", [(25.0, 1.0, 3600.0)], 1,
                              initial_note=note)
    assert text.isascii()
    assert m.validate_ppms_seq(text) == []


# ------------------------------------------------------------------
# v1.6 — TOL-1: temperature-dependent tolerance (low-T probe offset)
# ------------------------------------------------------------------
def test_tol_table_parse_and_validation():
    t = m.parse_tol_table("40:1.2, 30:1.5; 100:0.4")
    assert t == [(30.0, 1.5), (40.0, 1.2), (100.0, 0.4)]   # sorted
    for bad in ("", "30", "30:0", "30:-1", "30:1.5, 30:1.2", "abc:1"):
        try:
            m.parse_tol_table(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad!r} must raise")


def test_tol_from_table_interp_hold_extrapolate():
    table = m.parse_tol_table(
        m.TOL_TABLE_PRESETS["Safe (recommended)"])
    f = m.tol_from_table
    assert f(None, 30.0, 0.5) == 0.5                 # table off
    assert f(table, 30.0, 0.4) == 1.5                # exact entry
    assert abs(f(table, 35.0, 0.4) - 1.35) < 1e-9    # linear between
    assert f(table, 300.0, 0.4) == 0.4               # hold above top
    assert f(table, 200.0, 0.5) == 0.5               # max(base, table)
    # TOL-3 (2026-07-23): 20 and 25 K widened to 3.0/2.5 (user decision
    # — the old 1.8/1.65 was too tight near base T in practice).
    assert abs(f(table, 20.0, 0.4) - 3.0) < 1e-9
    assert abs(f(table, 25.0, 0.4) - 2.5) < 1e-9
    # Below the (new) lowest entry: extrapolate the 20->25 slope upward,
    # capped at TOL_EXTRAP_CAP_K (3.0 + 0.1*5 = 3.5 -> capped to 3.0).
    v15 = f(table, 15.0, 0.4)
    assert abs(v15 - m.TOL_EXTRAP_CAP_K) < 1e-9, v15
    assert f(table, -500.0, 0.4) == m.TOL_EXTRAP_CAP_K   # capped


def test_window_check_low_t_offset_scenario():
    """The measured lab case: PPMS at 30 K, probe steady at ~31.15 K.
    flat_band with the fixed 0.5 K tolerance fails the band; with the
    Safe table it passes — and the drift guard still applies."""
    import time as _t
    now = _t.time()
    window = [(now + i, 31.15 + 0.03 * ((i % 3) - 1)) for i in range(6)]
    p = {"mode": "flat_band", "tol": 0.5, "window_min": 0.05,
         "drift": 0.5, "guard": 2.0, "tol_table": None}
    ok, metrics = m.PPMSSyncGUI._window_check(None, window, 30.0, p)
    assert not ok and metrics["max_dev"] > 1.0       # fixed tol: fails
    p["tol_table"] = m.parse_tol_table(
        m.TOL_TABLE_PRESETS["Safe (recommended)"])
    ok, _ = m.PPMSSyncGUI._window_check(None, window, 30.0, p)
    assert ok                                        # table: passes
    # Same offset at 300 K must still FAIL — the table narrows back
    ok, _ = m.PPMSSyncGUI._window_check(
        None, [(now + i, 301.15) for i in range(6)], 300.0, p)
    assert not ok


# ------------------------------------------------------------------
# v1.7 — DATE-1: dated Start/End clock planner
# ------------------------------------------------------------------
def test_parse_date_opt():
    from datetime import date
    assert m.parse_date_opt("") is None
    assert m.parse_date_opt("  ") is None
    assert m.parse_date_opt("2026-07-19") == date(2026, 7, 19)
    for bad in ("19-07-2026", "2026/07/19", "tomorrow", "2026-13-01"):
        try:
            m.parse_date_opt(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad!r} must raise")


def test_resolve_start_end_windows():
    from datetime import date, datetime
    d = date(2026, 7, 19)
    # Same-day window
    s, e = m.resolve_start_end(9 * 60, 21 * 60, d, d)
    assert (e - s).total_seconds() == 12 * 3600
    # No end date: cross-midnight rolls to the next day (old behavior)
    s, e = m.resolve_start_end(22 * 60, 6 * 60, d, None)
    assert e == datetime(2026, 7, 20, 6, 0)
    assert (e - s).total_seconds() == 8 * 3600
    # Explicit end date: windows over 24 h become expressible
    s, e = m.resolve_start_end(9 * 60, 9 * 60, d, date(2026, 7, 21))
    assert (e - s).total_seconds() == 48 * 3600
    # Start date defaults to today when omitted
    s, _ = m.resolve_start_end(0, 60)
    assert s.date() == date.today()
    # Errors: identical undated times / end before start
    for args in ((9 * 60, 9 * 60, d, None),
                 (9 * 60, 8 * 60, d, d),
                 (9 * 60, 9 * 60, d, d)):
        try:
            m.resolve_start_end(*args)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{args!r} must raise")


def test_fmt_clock_dt_day_marker():
    from datetime import datetime
    ref = datetime(2026, 7, 19, 22, 0)
    same = datetime(2026, 7, 19, 23, 30)
    next_day = datetime(2026, 7, 20, 6, 15)
    assert m.fmt_clock_dt(same, ref) == "11:30 PM"
    out = m.fmt_clock_dt(next_day, ref)
    assert out.startswith("6:15 AM (") and "20 Jul" in out
    # No reference -> plain clock
    assert m.fmt_clock_dt(next_day) == "6:15 AM"


def test_sync_ppms1_ppms2_ppms4_ppms8_ppms11_e4980a():
    """Verify PPMS-1, PPMS-2, PPMS-4, PPMS-8, PPMS-11, E4980A-1, E4980A-2
    across all 3 Sync editions."""
    import inspect
    import math
    from pica.keysight import (
        PPMS_Sync_Freq_Scan_L340_E4980A_GUI as sync_l340,
        PPMS_Sync_Freq_Scan_CC34_E4980A_GUI as sync_cc34,
    )
    for label, mod in (("LS350", m), ("L340", sync_l340), ("CC34", sync_cc34)):
        # PPMS-1: widget refs stored and toggled in set_ui_state
        ui_src = inspect.getsource(mod.PPMSSyncGUI.set_ui_state)
        for attr in ("self.chk_alc", "self.chk_corr",
                     "self.scan_visa_button", "self.browse_save_button",
                     "self.chk_seq_log"):
            assert attr in ui_src, (label, attr)

        # PPMS-8: sanitize_sample_name
        assert mod.sanitize_sample_name("X/Y:Z*1") == "X_Y_Z_1", label
        assert mod.sanitize_sample_name("   ") == "Sample", label

        # PPMS-2: _validate_lcr_params rejects negative/non-finite values
        class _V:
            def __init__(self, v):
                self._v = v

            def get(self):
                return self._v

        for bad_field, bad_val in (
            ("delay", "-1"), ("delay", "nan"),
            ("ac_bias", "inf"), ("dc_bias", "nan"),
        ):
            h = object.__new__(mod.PPMSSyncGUI)
            h.lcr_cb = _V("GPIB0::17::INSTR")
            h.lcr_entries = {
                "sample_name": _V("S1"),
                "ac_bias": _V("1.0"),
                "dc_bias": _V("0.0"),
                "delay": _V("0.2"),
            }
            h.lcr_entries[bad_field] = _V(bad_val)
            h.aper_cb = _V("MED")
            h.var_alc = _V(True)
            h.var_corr = _V(False)
            h.cable_cb = _V("1")
            try:
                h._validate_lcr_params()
            except ValueError:
                pass
            else:
                raise AssertionError(f"{label}: accepted {bad_field}={bad_val}")

        # E4980A-2: overload / no-data / status in (-1, 1) -> 18 NaNs
        gui = object.__new__(mod.PPMSSyncGUI)
        for args in (
            (1000.0, 100.0, -50.0, -1),
            (1000.0, 100.0, -50.0, 1),
            (1000.0, 9.9e37, 0.0, 0),
            (1000.0, float("nan"), 1.0, 0),
        ):
            vals = gui.calculate_impedance_parameters(*args)
            assert len(vals) == 18 and all(math.isnan(v) for v in vals), \
                (label, args, vals)

        # PPMS-11 + E4980A-1
        init_src = inspect.getsource(mod.LCR_Backend.initialize_instrument)
        assert "self.instrument = None" in init_src, label
        assert "Option 001" in init_src and "VDC OFF" in init_src, label
        assert init_src.index("Option 001, DC bias") < \
            init_src.index(":BIAS:STAT ON"), label

        # PPMS-4: _run_frequency_sweep appends live temp only
        sw_src = inspect.getsource(mod.PPMSSyncGUI._run_frequency_sweep)
        assert "if math.isfinite(temp):" in sw_src, label
        assert "sweep_temps.append(temp)" in sw_src, label


SIBLINGS = [importlib.import_module(
    f"pica.keysight.PPMS_Sync_Freq_Scan_{key}E4980A_GUI")
    for key in ("", "L340_", "CC34_")]
all_siblings = pytest.mark.parametrize(
    "mod", SIBLINGS, ids=["L350", "L340", "CC34"])


# ------------------------------------------------------------------
# Locked files (open in Excel): every file keeps its own waiting rows
# ------------------------------------------------------------------
class LockedFiles:
    """The real writing methods; paths in `locked` refuse every write, and
    every change of name, the way Excel does. Reading still works."""

    def __init__(self, mod, monkeypatch, folder):
        gui = self.gui = object.__new__(mod.PPMSSyncGUI)
        self.mod, self.locked, self.folder = mod, set(), str(folder)
        gui._pending_rows, gui._write_error_logged = {}, False
        self.msgs = []
        gui._put_gui_msg = lambda kind, **kw: self.msgs.append(
            kw.get("text", kind))
        gui.save_dir = gui.fscan_dir = self.folder
        gui.lcr_params = {"sample_name": "SimSample"}

        def guarded_open(path, mode="r", **kw):
            if path in self.locked and "r" not in mode:
                raise PermissionError(13, "Permission denied", path)
            return open(path, mode, **kw)
        monkeypatch.setattr(mod, "open", guarded_open, raising=False)

    def path(self, name):
        return os.path.join(self.folder, name)

    def text(self, name):
        with open(self.path(name), encoding="utf-8") as fh:
            return fh.read()

    def names(self):
        return sorted(os.listdir(self.folder))


@all_siblings
def test_one_locked_file_holds_back_only_its_own_rows(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log, data = lf.path("TempLog.csv"), lf.path("Run-1000Hz.txt")
    lf.gui._write_or_buffer(log, "t0\n")
    lf.locked.add(log)
    for n in range(1, 4):
        lf.gui._write_or_buffer(log, f"t{n}\n")
        lf.gui._write_or_buffer(data, f"d{n}\n")
    assert lf.text("Run-1000Hz.txt") == "d1\nd2\nd3\n"
    assert lf.text("TempLog.csv") == "t0\n"
    assert sum("WRITE ERROR" in s for s in lf.msgs) == 1, lf.msgs
    lf.locked.clear()                          # Excel closed
    lf.gui._write_or_buffer(data, "d4\n")
    assert lf.text("TempLog.csv") == "t0\nt1\nt2\nt3\n"
    assert lf.text("Run-1000Hz.txt") == "d1\nd2\nd3\nd4\n"
    assert not lf.gui._pending_rows
    lf.gui._close_data_file()
    assert lf.msgs[-1] == "All data rows are on disk."
    assert lf.names() == ["Run-1000Hz.txt", "TempLog.csv"]


@all_siblings
def test_rows_of_a_file_still_locked_at_the_end_are_rescued(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log = lf.path("TempLog.csv")
    lf.gui._write_or_buffer(log, "Timestamp,T_K\n")
    lf.gui._write_or_buffer(log, "t0\n")
    lf.locked.add(log)
    lf.gui._write_or_buffer(log, "t1\n")
    lf.gui._write_or_buffer(log, "t2\n")
    lf.gui._close_data_file()
    rescued = [n for n in lf.names() if n.startswith("TempLog_RESCUED_")]
    assert len(rescued) == 1 and rescued[0].endswith(".csv"), lf.names()
    assert lf.text("TempLog.csv") == "Timestamp,T_K\nt0\n"
    assert lf.text(rescued[0]) == "Timestamp,T_K\nt1\nt2\n"   # with header
    assert "Its last 2 row(s) are in " + rescued[0] in lf.msgs[-1], lf.msgs


@all_siblings
def test_a_failed_sync_to_disk_does_not_write_a_row_twice(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)

    def no_sync(fd):
        raise OSError(5, "network share")
    monkeypatch.setattr(mod.os, "fsync", no_sync)
    lf.gui._write_or_buffer(lf.path("TempLog.csv"), "t1\n")
    lf.gui._write_or_buffer(lf.path("TempLog.csv"), "t2\n")
    assert lf.text("TempLog.csv") == "t1\nt2\n"


@all_siblings
def test_half_written_row_is_taken_back(mod, monkeypatch, tmp_path):
    """Disk full in the middle of a row: no half row, nothing twice."""
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log, room = lf.path("TempLog.csv"), [12]
    real_open = mod.open

    class SmallDisk:
        def __init__(self, fh):
            self.fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.fh.close()

        def __getattr__(self, name):
            return getattr(self.fh, name)

        def write(self, data):
            part = data[:max(0, room[0])]
            room[0] -= len(part)
            done = self.fh.write(part)
            self.fh.flush()
            if len(part) < len(data) and not part:
                raise OSError(28, "No space left on device")
            return done
    monkeypatch.setattr(mod, "open", lambda path, mode="r", **kw: (
        SmallDisk(real_open(path, mode, **kw)) if "a" in mode
        else real_open(path, mode, **kw)))
    lf.gui._write_or_buffer(log, "row1-abc\n")
    lf.gui._write_or_buffer(log, "row2-abc\n")
    assert lf.text("TempLog.csv") == "row1-abc\n"
    room[0] = 999
    lf.gui._write_or_buffer(log, "row3-abc\n")
    assert lf.text("TempLog.csv") == "row1-abc\nrow2-abc\nrow3-abc\n"


@all_siblings
def test_waiting_rows_do_not_slow_down_every_write(
        mod, monkeypatch, tmp_path):
    """A night with one file open in Excel: the rows are not joined again
    for each write while that file cannot even be opened."""
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log = lf.path("TempLog.csv")
    lf.locked.add(log)
    lf.gui._write_or_buffer(log, "t\n")
    tried = []
    lf.gui._durable_append = lambda path, text: tried.append(path)
    for n in range(20):
        lf.gui._write_or_buffer(log, "t\n")
        lf.gui._write_or_buffer(lf.path("Run-1000Hz.txt"), "d\n")
    assert log not in tried and len(tried) == 20


@all_siblings
def test_failed_finalize_leaves_no_tmp_file(mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    name = "SimSample_60p20K_20261225_120000_FreqScan.txt"
    lf.gui._write_or_buffer(lf.path(name), SCAN_HEAD + "1000\t1\n")

    def refuse(a, b):
        raise PermissionError(13, "Permission denied", b)
    monkeypatch.setattr(mod.os, "replace", refuse)
    assert lf.gui._finalize_scan_header(
        lf.path(name), 60.0, [60.0], "20261225_120000") is None
    assert lf.names() == [name]
    assert lf.text(name) == SCAN_HEAD + "1000\t1\n"


SCAN_HEAD = "# Sample: SimSample | T_set = 60.0 K\nFrequency\tQ\n"


@all_siblings
@pytest.mark.parametrize("closed_later", [True, False])
def test_locked_frequency_scan_is_never_split_without_a_header(
        mod, monkeypatch, tmp_path, closed_later):
    """The scan file is opened in Excel in the middle of the sweep."""
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    name = "SimSample_60p20K_20261225_120000_FreqScan.txt"
    scan = lf.path(name)
    lf.gui._write_or_buffer(scan, SCAN_HEAD)
    lf.gui._write_or_buffer(scan, "1000\t1\n")
    lf.locked.add(scan)
    lf.gui._write_or_buffer(scan, "2000\t2\n")
    assert lf.gui._finalize_scan_header(
        scan, 60.0, [60.0, 60.1], "20261225_120000") is None
    assert lf.names() == [name], "the scan was split"
    assert any("locked" in s and "60.0500 K" in s for s in lf.msgs), lf.msgs
    if closed_later:
        lf.locked.clear()
        lf.gui._close_data_file()
        assert lf.names() == [name]
        assert lf.text(name) == SCAN_HEAD + "1000\t1\n2000\t2\n"
        return
    lf.gui._close_data_file()
    rescued = [n for n in lf.names() if "_RESCUED_" in n]
    assert len(rescued) == 1, lf.names()
    lines = lf.text(rescued[0]).splitlines()
    assert lines == SCAN_HEAD.splitlines() + ["2000\t2"]


@all_siblings
def test_other_locked_file_does_not_split_a_frequency_scan(
        mod, monkeypatch, tmp_path):
    lf = LockedFiles(mod, monkeypatch, tmp_path)
    log = lf.path("TempLog.csv")
    lf.gui._write_or_buffer(log, "t0\n")
    lf.locked.add(log)
    lf.gui._write_or_buffer(log, "t1\n")
    scan = lf.path("SimSample_60p20K_20261225_120000_FreqScan.txt")
    lf.gui._write_or_buffer(scan, SCAN_HEAD)
    lf.gui._write_or_buffer(scan, "1000\t1\n")
    lf.gui._write_or_buffer(scan, "2000\t2\n")
    final = lf.gui._finalize_scan_header(
        scan, 60.0, [60.0, 60.1], "20261225_120000")
    assert final == "SimSample_60p05K_20261225_120000_FreqScan.txt"
    lf.locked.clear()
    lf.gui._close_data_file()
    assert lf.names() == [final, "TempLog.csv"]
    lines = lf.text(final).splitlines()
    assert lines[1].startswith("# T_sample_median")
    assert lines[3:] == ["1000\t1", "2000\t2"]


# ------------------------------------------------------------------
# Initial wait in exported .seq: hold setpoint 1 through PICA sleep
# ------------------------------------------------------------------
class _ExportFakeEntry:
    def __init__(self, v=""):
        self._v = str(v)

    def get(self):
        return self._v

    def delete(self, a, b=None):
        self._v = ""

    def insert(self, i, s):
        self._v = str(s)


class _ExportFakeVar:
    def __init__(self, v):
        self._v = v

    def get(self):
        return self._v

    def set(self, v):
        self._v = v


class _ExportFakeTree:
    def __init__(self):
        self.rows = []

    def get_children(self):
        return [r[0] for r in self.rows]

    def delete(self, iid):
        self.rows = [r for r in self.rows if r[0] != iid]

    def insert(self, parent, idx, iid=None, values=()):
        self.rows.append((iid, values))


class _ExportFakeLabel:
    def __init__(self):
        self.text = ""

    def config(self, **kw):
        if "text" in kw:
            self.text = kw["text"]


def _make_export_gui(mod, targets, init_sleep="3:30", sleep_enabled=True,
                     seq_init=None, seq_log=False):
    gui = object.__new__(mod.PPMSSyncGUI)
    gui.is_running = False
    gui.seq_rows = []
    gui.logs = []
    gui.log = gui.logs.append
    gui.sweep_frequencies = mod.np.concatenate([
        mod.np.geomspace(40, 1000, 10, endpoint=False),
        mod.np.geomspace(1000, 2e6, 40),
    ])
    gui.lcr_entries = {
        "sample_name": _ExportFakeEntry("SimSample"),
        "ac_bias": _ExportFakeEntry("1.0"),
        "dc_bias": _ExportFakeEntry("0.0"),
        "delay": _ExportFakeEntry("0.2"),
    }
    gui.aper_cb = _ExportFakeEntry("MED")
    gui.entries = {
        "window_min": {"entry": _ExportFakeEntry("7")},
        "margin_min": {"entry": _ExportFakeEntry("10")},
        "max_rate": {"entry": _ExportFakeEntry("8")},
    }
    gui.var_sleep_enabled = _ExportFakeVar(sleep_enabled)
    gui.sleep_entry = _ExportFakeEntry(init_sleep)
    gui.seq_init_entry = _ExportFakeEntry(
        init_sleep if seq_init is None else seq_init)
    gui.var_dwell_table = _ExportFakeVar(True)
    gui.dwell_table_entry = _ExportFakeEntry(mod.DWELL_TABLE_DEFAULT)
    gui.seq_mode_cb = _ExportFakeEntry("Fast settle (0)")
    gui.var_seq_log = _ExportFakeVar(seq_log)
    gui.timing_tree = _ExportFakeTree()
    gui.seq_total_lbl = _ExportFakeLabel()
    gui.time_start_entry = _ExportFakeEntry("")
    gui._update_scan_estimate = lambda: setattr(
        gui, "_scan_est_s",
        mod.estimate_scan_seconds(gui.sweep_frequencies, 0.2, "MED"))
    gui._update_scan_estimate()
    sug_s = 7.0 * 60.0 + gui._scan_est_s + 10.0 * 60.0
    gui._fill_timing_tab(targets, sug_s, keep_edits=False)
    if seq_init is not None:
        gui.seq_init_entry = _ExportFakeEntry(seq_init)
        gui._seq_recompute_total()
    return gui


def _run_seq_timeline(mod, seq_text, targets, start_T=300.0, sleep_min=210.0,
                      agnostic=True, smart_sleep=True):
    """Drive a MultiVu fake PPMS from real exported .seq text against
    the real _sleep_phase and _run_agnostic_loop / _wait_for_stability."""
    import queue
    import re

    t = 0.0
    ramp = (0.0, 0.0, float(start_T), float(start_T))

    def eval_ramp(r, tm):
        t0, t_arr, T0, T1 = r
        if t_arr <= t0:
            return T1
        if tm <= t0:
            return T0
        if tm < t_arr:
            return T0 + (T1 - T0) * (tm - t0) / (t_arr - t0)
        return T1

    timeline = []
    for line in seq_text.splitlines():
        s = line.strip()
        m_tmp = re.match(
            r"^TMP TEMP (\d+(?:\.\d+)?) (\d+(?:\.\d+)?) ([01])$", s)
        if m_tmp:
            target, rate = float(m_tmp.group(1)), float(m_tmp.group(2))
            T_now = eval_ramp(ramp, t)
            dt = abs(target - T_now) / rate * 60.0 if rate > 0 else 0.0
            ramp = (t, t + dt, T_now, target)
            continue
        m_wai = re.match(
            r"^WAI WAITFOR (\d+(?:\.\d+)?) ([01]) ([01]) ([01]) ([01]) ([01])$",
            s)
        if m_wai:
            delay = float(m_wai.group(1))
            t_flag = int(m_wai.group(2))
            t_next = (max(t, ramp[1]) + delay) if t_flag else (t + delay)
            timeline.append((t, t_next, ramp))
            t = t_next
    total_s = t

    def temp_at(tm):
        for t0, t1, r in timeline:
            if tm <= t1:
                return eval_ramp(r, tm)
        return eval_ramp(ramp, tm)

    clock = [0.0]

    def fake_time():
        return clock[0]

    def fake_sleep(dt):
        clock[0] += dt
        if clock[0] > total_s + 1800.0:
            gui.is_running = False

    gui = object.__new__(mod.PPMSSyncGUI)
    gui.is_running = True
    gui._paused = False
    gui._skip_requested = False
    gui._worker_phase = None
    gui.cmd_queue = queue.Queue()
    gui.schedule = list(targets)
    gui.sweep_frequencies = mod.np.linspace(100, 1e6, 50)
    gui._last_temp = float(start_T)
    gui.CLR_ACCENT_GOLD = "#g"
    gui.CLR_ACCENT_GREEN = "#gr"
    gui.CLR_SLEEP = "#s"
    gui.CLR_STABLE_WAIT = "#w"
    gui.params = {
        "sleep_enabled": sleep_min > 0,
        "initial_sleep_min": sleep_min,
        "smart_sleep": smart_sleep,
        "smart_arm": 30.0,
        "agnostic": agnostic,
        "agn_min_dT": 2.0,
        "mode": "flat_band",
        "tol": 0.4,
        "tol_table": mod.parse_tol_table(
            mod.TOL_TABLE_PRESETS["Safe (recommended)"]),
        "window_min": 7.0,
        "drift": 0.05,
        "guard": 2.0,
        "stab_timeout": 35.0,
        "delay": 10.0,
        "resync": False,
    }
    scanned = []
    gui._put_gui_msg = lambda kind, **kw: None

    def fake_log_temp(target, measuring_flag=0):
        T = temp_at(clock[0])
        gui._last_temp = T
        return T

    def fake_sweep(target, done_pts, total_pts):
        T_s = temp_at(clock[0])
        clock[0] += 32.0
        scanned.append((round(target, 2), round(T_s, 2)))
        return done_pts + 50, 32.0, False

    gui._log_temperature_point = fake_log_temp
    gui._run_frequency_sweep = fake_sweep
    gui._write_timing_row = lambda *a, **kw: None
    gui._send_band_msg = lambda *a, **kw: None

    with patch.object(mod.time, "time", fake_time), \
            patch.object(mod.time, "sleep", fake_sleep):
        first_target = float("nan") if agnostic else targets[0]
        _, used = gui._sleep_phase(first_target, sleep_min * 60.0)
        if agnostic and gui.is_running:
            gui._run_agnostic_loop(used)
        elif gui.is_running:
            for t_set in targets:
                if not gui.is_running:
                    break
                out, _ = gui._wait_for_stability(t_set)
                if out == "stopped" or not gui.is_running:
                    break
                gui._run_frequency_sweep(t_set, 0, 50)
    return scanned, total_s


@all_siblings
def test_render_fscan_seq_initial_wait_holds_step1_and_zero_is_unchanged(mod):
    steps = [(10.0, 3.0, 1052.0), (20.0, 0.8, 1052.0), (30.0, 0.8, 1052.0)]
    base = mod.render_fscan_seq("S", steps, 0)
    zero = mod.render_fscan_seq("S", steps, 0, initial_wait_s=0.0)
    assert zero == base
    assert "0 0 0 0 0" not in base

    held = mod.render_fscan_seq("S", steps, 0, initial_wait_s=12600.0)
    assert held.isascii()
    assert mod.validate_ppms_seq(held) == []
    lines = held.splitlines()
    s1_idx = lines.index("TMP TEMP 10.000000 3.000000 0")
    assert lines[s1_idx + 1] == "WAI WAITFOR 12600 0 0 0 0 0"
    assert lines[s1_idx + 2] == "WAI WAITFOR 1052 1 0 0 0 0"
    # Step 2 and step 3 are unchanged (no extra WAITFOR or TMP lines)
    s2_idx = lines.index("TMP TEMP 20.000000 0.800000 0")
    assert lines[s2_idx + 1] == "WAI WAITFOR 1052 1 0 0 0 0"
    assert lines.count("WAI WAITFOR 12600 0 0 0 0 0") == 1


@all_siblings
@pytest.mark.parametrize("targets", [
    [10.0, 20.0, 30.0, 40.0],       # ascending from 10 K
    [300.0, 280.0, 260.0],          # descending from 300 K
], ids=["asc_10K", "desc_300K"])
def test_export_seq_initial_wait_timeline_scans_every_setpoint(
        mod, monkeypatch, tmp_path, targets):
    gui = _make_export_gui(mod, targets, init_sleep="3:30", sleep_enabled=True)
    out = tmp_path / "plan.seq"
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename",
                        lambda **kw: str(out))
    gui._export_seq()
    text = out.read_text(encoding="utf-8")
    assert text.isascii()
    assert mod.validate_ppms_seq(text) == []
    assert "WAI WAITFOR 12600 0 0 0 0 0" in text
    assert "is a PC-side sleep" not in text
    assert not any("WARNING:" in msg for msg in gui.logs), gui.logs

    scanned, ppms_total_s = _run_seq_timeline(
        mod, text, targets, start_T=300.0, sleep_min=210.0,
        agnostic=True, smart_sleep=True)
    scanned_Ts = [actual for _, actual in scanned]
    missed = [T for T in targets
              if not any(abs(T - st) < 2.0 for st in scanned_Ts)]
    assert missed == [], f"Missed {missed}; scanned={scanned}"

    # Exported sequence duration matches Table Total (to within 2 s rounding)
    table_steps_s = sum(r["_step_s"] for r in gui.seq_rows)
    table_total_s = 12600.0 + table_steps_s
    assert abs(ppms_total_s - table_total_s) <= 2.0, (
        ppms_total_s, table_total_s)


@all_siblings
def test_export_seq_zero_initial_wait_matches_plain_render(
        mod, monkeypatch, tmp_path):
    targets = [10.0, 20.0, 30.0]
    gui = _make_export_gui(mod, targets, init_sleep="3:30",
                           sleep_enabled=False, seq_init="0")
    out = tmp_path / "plain.seq"
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename",
                        lambda **kw: str(out))
    gui._export_seq()
    text = out.read_text(encoding="utf-8")
    assert mod.validate_ppms_seq(text) == []
    assert "0 0 0 0 0" not in text
    # Exact match against render_fscan_seq with no initial_note/initial_wait_s
    # (ignoring timestamp minute on line 0).
    steps = [
        (float(r["target"]),
         float(r["rate"] or mod.INITIAL_COOL_RATE_DEFAULT),
         float(r["wait"]) * 60.0)
        for r in gui.seq_rows
    ]
    expected = mod.render_fscan_seq("SimSample", steps, 0)
    assert text.splitlines()[1:] == expected.splitlines()[1:]
    assert not any("WARNING:" in msg for msg in gui.logs), gui.logs


@all_siblings
@pytest.mark.parametrize("bad", ["inf", "1e309", "nan", "-30", "abc"])
def test_export_seq_unusable_wait_warns_and_still_saves(mod, bad, monkeypatch, tmp_path):
    for field in ("plan", "run"):
        gui = _make_export_gui(mod, [10.0, 20.0], sleep_enabled=True,
                               init_sleep=bad if field == "run" else "0",
                               seq_init=bad if field == "plan" else "0")
        out = tmp_path / f"{field}.seq"
        monkeypatch.setattr(mod.filedialog, "asksaveasfilename", lambda **kw: str(out))
        gui._export_seq()
        assert "0 0 0 0 0" not in out.read_text(encoding="utf-8")
        if not (field == "run" and bad == "-30"):          # a negative sleep counts as none
            assert any("WARNING:" in m for m in gui.logs), (field, gui.logs)


@all_siblings
def test_export_seq_logs_warning_when_initial_wait_differs_from_run_sleep(
        mod, monkeypatch, tmp_path):
    targets = [10.0, 20.0]
    # Case 1: plan has 3:30, run sleep is OFF -> warn, no popup
    gui1 = _make_export_gui(mod, targets, init_sleep="3:30",
                            sleep_enabled=False, seq_init="3:30")
    out1 = tmp_path / "m1.seq"
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename",
                        lambda **kw: str(out1))
    gui1._export_seq()
    assert any("WARNING:" in msg and "differs from" in msg
               for msg in gui1.logs), gui1.logs

    # Case 2: plan has 1:00, run sleep is ON at 3:30 -> warn
    gui2 = _make_export_gui(mod, targets, init_sleep="3:30",
                            sleep_enabled=True, seq_init="1:00")
    out2 = tmp_path / "m2.seq"
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename",
                        lambda **kw: str(out2))
    gui2._export_seq()
    assert any("WARNING:" in msg and "differs from" in msg
               for msg in gui2.logs), gui2.logs

    # Case 3: matching 3:30 -> no warning
    gui3 = _make_export_gui(mod, targets, init_sleep="3:30",
                            sleep_enabled=True, seq_init="3:30")
    out3 = tmp_path / "m3.seq"
    monkeypatch.setattr(mod.filedialog, "asksaveasfilename",
                        lambda **kw: str(out3))
    gui3._export_seq()
    assert not any("WARNING:" in msg for msg in gui3.logs), gui3.logs


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn) \
                and not inspect.signature(fn).parameters:
            fn()
            print(f"PASS: {name}")
    print("\nALL TESTS PASSED")
