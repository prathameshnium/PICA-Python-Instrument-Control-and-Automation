"""ROWS-KEPT-1 (23 Dec 2026): a locked data file neither loses rows nor stops
a run, in the scan and I-V programs; "output is off" needs a read-back."""
import glob
import importlib.util
import os
import queue
import sys
import threading
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
START, END = "class RowKeeper:", '''could not be written: {exc}")'''


def _copies():
    out = {}
    for path in glob.glob(os.path.join(ROOT, "pica", "**", "*.py"), recursive=True):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if START in text:
            out[os.path.relpath(path, ROOT).replace("\\", "/")] = text[text.index(START):text.index(END)]
    return out


COPIES = _copies()


def load(rel):
    name = "rows_kept_" + os.path.basename(rel)[:-3]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


@pytest.fixture
def lock(monkeypatch):
    """lock.on = True: no file of the program can be opened for appending."""
    state = MagicMock(on=False)

    def use(mod):
        real = mod.RowKeeper._save_bytes

        def write(path, data):
            if state.on and "_RESCUED_" not in path:
                raise PermissionError("locked")
            real(path, data)
        monkeypatch.setattr(mod.RowKeeper, "_save_bytes", staticmethod(write))
    state.use = use
    return state


def test_copies_are_the_same():
    assert len(COPIES) == 28, sorted(COPIES)
    assert len(set(COPIES.values())) == 1


def test_rows_come_back_in_order_or_go_to_a_second_file(lock, tmp_path):
    mod = load("pica/keithley/k2400/IV_K2400_GUI.py")
    lock.use(mod)
    logs, path = [], str(tmp_path / "a.csv")
    keep = mod.RowKeeper(logs.append)
    keep.append(path, "1\n", eol="\n")
    lock.on = True
    assert keep.append(path, "2\n", eol="\n") is False
    keep.append(path, "3\n", eol="\n")
    lock.on = False
    keep.append(path, "4\n", eol="\n")
    assert (tmp_path / "a.csv").read_bytes() == b"1\n2\n3\n4\n" and len(logs) == 2
    lock.on = True
    keep.append(path, "5\n", eol="\n")
    keep.finish()
    rescued = list(tmp_path.glob("a_RESCUED_*.csv"))
    assert len(rescued) == 1 and rescued[0].read_bytes() == b"5\n" and not keep.waiting


PASSIVE = [r for r in COPIES if "Temprature_Scan_Passive" in r]


@pytest.mark.parametrize("rel", PASSIVE, ids=os.path.basename)
def test_passive_scan_one_file_open_in_excel(rel, monkeypatch, tmp_path):
    """Only the locked file waits; at Stop its rows go to a second file."""
    mod = load(rel)
    real = mod.RowKeeper._save_bytes

    def write(path, data):
        if os.path.basename(path) == "a.dat":
            raise PermissionError("open in Excel")
        real(path, data)
    monkeypatch.setattr(mod.RowKeeper, "_save_bytes", staticmethod(write))
    g, logs = object.__new__(mod.Integrated_CT_GUI), []
    g.log, g.data_queue = logs.append, queue.Queue()
    a, b = str(tmp_path / "a.dat"), str(tmp_path / "b.dat")
    for i in range(3):
        g._write_or_buffer(a, f"{i}\n")
        g._write_or_buffer(b, f"{i}\n")
    assert (tmp_path / "b.dat").read_text() == "0\n1\n2\n"
    g._drain_queue_at_stop()
    rescued = list(tmp_path.glob("a_RESCUED_*.dat"))
    assert len(rescued) == 1 and rescued[0].read_text() == "0\n1\n2\n"
    assert len(PASSIVE) == 3 and not g._keeper().waiting


@pytest.mark.parametrize("rel", PASSIVE, ids=os.path.basename)
def test_passive_scan_keeps_rows_when_the_disk_is_full(rel, monkeypatch, tmp_path):
    mod = load(rel)
    real, full = mod.RowKeeper._save_bytes, MagicMock(on=True)

    def write(path, data):
        if full.on:
            raise OSError(28, "No space left on device")
        real(path, data)
    monkeypatch.setattr(mod.RowKeeper, "_save_bytes", staticmethod(write))
    g, logs = object.__new__(mod.Integrated_CT_GUI), []
    g.log, g.data_queue, g.root = logs.append, queue.Queue(), MagicMock()
    path = str(tmp_path / "a.dat")
    g._write_or_buffer(path, "1\n")
    g._write_or_buffer(path, "2\n")
    g._drain_queue_at_stop()
    assert len(g._keeper().waiting) == 1 and any("still in memory" in t for t in logs)
    ask = MagicMock(return_value=False)
    monkeypatch.setattr(mod.messagebox, "askyesno", ask)
    g._close_window()                            # still full: asks, stays open
    assert ask.called and not g.root.destroy.called
    full.on = False
    g._close_window()                            # space again: saved, closes
    assert g.root.destroy.called and ask.call_count == 1
    assert (tmp_path / "a.dat").read_text() == "1\n2\n"
    assert len(list(tmp_path.iterdir())) == 1


FSCAN = [r for r in COPIES if "/Frequency_Scan" in r and "K6221" not in r]


@pytest.mark.parametrize("rel", FSCAN, ids=os.path.basename)
def test_frequency_scan_reaches_its_end_with_a_locked_file(rel, lock, tmp_path):
    """The end of the sweep switches the bias / AC signal off."""
    mod = load(rel)
    lock.use(mod)
    lock.on = True
    alpha = "Alpha" in rel
    g = object.__new__(mod.AlphaAN_FreqScan_GUI if alpha else mod.LCR_Freq_GUI)
    logs, ended = [], []
    g.log = logs.append
    for name in ("root", "lbl_current_freq", "lbl_status", "progress_bar", "backend"):
        setattr(g, name, MagicMock())
    g._update_sweep_plot = lambda: None
    g._handle_sweep_completion = lambda: ended.append(1)
    g.data_queue, g.is_running, g.sweep_index = queue.Queue(), True, 0
    g.data_filepath = g.txt_filepath = str(tmp_path / "d.txt")
    g.dat_filepath = g.status_filepath = str(tmp_path / "s.txt")
    g.data_storage = MagicMock()
    g._plot_storage = MagicMock()
    for i in range(3):
        if alpha:
            g.data_queue.put(("POINT", (i, [1.0] * 9, [1.0] * 4, [1.0] * 18, 1)))
        else:
            g.data_queue.put((1e3 + i, 1.0, 1.0, 0, i))
    g.data_queue.put(("DONE", None) if alpha else ("DONE", None, None, None, None))
    for _ in range(5):
        if not ended:
            g._poll_queue()
    assert ended and any("rows are kept" in t for t in logs), logs
    lock.on = False
    g._keeper().finish()
    assert len((tmp_path / "d.txt").read_text().splitlines()) == 3, logs


IV = [r for r in COPIES if "/IV_K" in r]


@pytest.mark.parametrize("rel", IV, ids=os.path.basename)
def test_iv_rows_survive_a_locked_file(rel, lock, tmp_path):
    mod = load(rel)
    lock.use(mod)
    g = object.__new__(next(v for v in vars(mod).values()
                            if isinstance(v, type) and hasattr(v, "_append_row")))
    g.log, g.data_filepath = lambda t: None, str(tmp_path / "iv.csv")
    n = g._append_row.__code__.co_argcount - 1
    for i in range(4):
        lock.on = i in (1, 2)
        g._append_row(*[float(i)] * n)
    raw = (tmp_path / "iv.csv").read_bytes()
    assert raw.count(b"\r\n") == 4 == raw.count(b"\n")
    assert [float(line.replace(b"\t", b",").split(b",")[0]) for line in raw.splitlines()] == [0, 1, 2, 3]


CV = [r for r in COPIES if "/CV_" in r]


@pytest.mark.parametrize("rel", CV, ids=os.path.basename)
def test_cv_worker_keeps_its_rows(rel, lock, tmp_path):
    mod = load(rel)
    lock.use(mod)
    q = queue.Queue()
    w = mod.CVWorker({}, MagicMock(), threading.Event(), q)
    path = str(tmp_path / "cv.txt")
    lock.on = True
    w._append(path, "a\n")
    lock.on = False
    w._append(path, "b\n")
    assert (tmp_path / "cv.txt").read_bytes() == b"a\nb\n"


@pytest.mark.parametrize("rel", [r for r in IV if "K6517B" not in r and "DC_Sweep" not in r],
                         ids=os.path.basename)
@pytest.mark.parametrize("reply", ["0", "1", "dead"])
def test_output_is_off_needs_a_read_back(rel, reply):
    mod = load(rel)

    def ask(_cmd):
        if reply == "dead":
            raise IOError("TMO")
        return reply
    problem = mod.output_off_problem(ask)
    assert (problem == "") == (reply == "0")
    g = object.__new__(next(v for v in vars(mod).values()
                            if isinstance(v, type) and hasattr(v, "_finish_run")))
    logs = []
    for name in ("start_button", "stop_button", "root", "set_ui_state", "_set_banner", "_beep"):
        setattr(g, name, MagicMock())
    g.log, g.data_filepath, g.data_storage = logs.append, None, {'current': [1]}
    g.backend = MagicMock(off_problem=problem)
    g._finish_run("stopped")
    assert any("Output is OFF" in t for t in logs) == (reply == "0")
    assert any("NOT CONFIRMED" in t for t in logs) == (reply != "0")
    # never connected: nothing was asked, so nothing may be claimed
    b = object.__new__(next(v for k, v in vars(mod).items() if k.endswith("Backend") and hasattr(v, "shutdown")))
    b.keithley = b.k2400 = b.k6221 = b.k2182 = None
    b.last_current_a = 0.0
    b.shutdown()
    assert b.off_problem


@pytest.mark.parametrize("rel", [r for r in CV if "KE4980A" in r], ids=os.path.basename)
@pytest.mark.parametrize("state", ["0", "1"])
def test_cv_bias_off_needs_a_read_back(rel, state):
    mod = load(rel)
    link = object.__new__(mod.E4980ALink)
    link.inst, link.sleep, link.bias_target = MagicMock(), lambda s: None, 0.0
    link.inst.query = lambda cmd: state if "STAT" in cmd else "0"
    assert link.force_zero_bias() is (state == "0")
    link.inst.query = MagicMock(side_effect=IOError("TMO"))
    assert link.force_zero_bias() is False


AC = [r for r in COPIES if "K6221_K197A" in r or "K6221_SR830" in r]


@pytest.mark.parametrize("rel", AC, ids=os.path.basename)
def test_ac_scan_reaches_its_end_with_a_locked_file(rel, lock, tmp_path):
    mod = load(rel)
    lock.use(mod)
    lock.on = True
    g = object.__new__(next(v for v in vars(mod).values()
                            if isinstance(v, type) and hasattr(v, "_record_point")))
    logs, path = [], tmp_path / "ac.csv"
    for name in ("root", "status_var", "readout_vars", "start_button", "stop_button", "disconnect_button",
                 "line_main", "line_sub", "ax_main", "ax_sub", "canvas", "_cancel_after"):
        setattr(g, name, MagicMock())
    g.log, g.data_filepath, g.is_running = logs.append, str(path), True
    g._shutdown_unconfirmed = lambda: False
    g.data_storage = MagicMock()
    g.data_queue = queue.Queue()
    keys = ("resistance magnitude voltage spread count locked_hz x y r_volts theta elapsed frequency "
            "current_peak current_rms resistivity sheet temperature").split()
    for i in range(3):
        g.data_queue.put(('point', dict(dict.fromkeys(keys, float(i)), problems=[])))
    g.data_queue.put(('done', "Sweep finished."))
    g._process_data_queue()
    assert g.is_running is False, logs
    rescued = list(tmp_path.glob("ac_RESCUED_*"))
    assert len(rescued) == 1 and len(rescued[0].read_text().splitlines()) == 3, logs


@pytest.mark.parametrize("reachable", [True, False])
def test_time_scan_switches_the_bias_off_after_a_lost_link(reachable, monkeypatch):
    mod = load("pica/keysight/Time_Scan_Dielectric_E4980A_GUI.py")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    lcr = object.__new__(mod.LCR_Backend)
    dead, back = MagicMock(), MagicMock()
    dead.write.side_effect = dead.query.side_effect = IOError("TMO")
    back.query = lambda c: "Agilent,E4980A,1,1" if "IDN" in c else "0"
    lcr.has_opt001, lcr.params, lcr.rm = False, {"lcr_visa": "x"}, MagicMock()
    lcr.rm.open_resource.return_value = back if reachable else dead
    lcr.instrument = dead
    assert lcr.close_instrument() is False            # the link was lost
    assert lcr.close_instrument() is reachable        # Stop: once more, for the bias only
    assert (":BIAS:STAT OFF" in [c.args[0] for c in back.write.call_args_list]) == reachable
    if reachable:
        assert lcr.close_instrument() is True and lcr.rm.open_resource.call_count == 1


@pytest.mark.parametrize("rel", ["pica/novocontrol/Temprature_Scan_AlphaAN_GUI.py",
                                 "pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py"], ids=os.path.basename)
def test_last_sweep_is_rescued_too(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        text = f.read()
    i = text.index("    def _finalize_stop(")
    assert 0 < text.index("_drain_queue_at_stop()", i) < text.index("_keeper().finish()", i)


@pytest.mark.parametrize("rel", IV, ids=os.path.basename)
def test_closing_the_window_saves_kept_rows(rel, lock, tmp_path, monkeypatch):
    mod = load(rel)
    lock.use(mod)
    lock.on = True
    monkeypatch.setattr(mod, "messagebox", MagicMock())
    g = object.__new__(next(v for v in vars(mod).values()
                            if isinstance(v, type) and hasattr(v, "_append_row")))
    g.log, g.data_filepath = lambda t: None, str(tmp_path / "iv.csv")
    g.root, g.backend, g.is_running = MagicMock(), MagicMock(last_shutdown_confirmed=True), False
    g._append_row(*[1.0] * (g._append_row.__code__.co_argcount - 1))
    g._on_closing()
    assert g.root.destroy.called and list(tmp_path.glob("iv_RESCUED_*"))


@pytest.mark.parametrize("stuck", [False, True])
@pytest.mark.parametrize("rel", [r for r in IV if "K6517B" not in r], ids=os.path.basename)
def test_shutdown_itself_reads_the_output_state(rel, stuck, monkeypatch):
    """A source that is ON when the shutdown starts: only a real OFF gives ''."""
    mod = load(rel)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    src = MagicMock(on=True)

    def off(cmd=""):
        if "OUTP" in cmd.upper() and "OFF" in cmd.upper() and not stuck:
            src.on = False
    src.write.side_effect = off
    src.shutdown.side_effect = lambda: off("OUTPUT OFF")        # pymeasure's 2400
    src.ask.side_effect = src.query.side_effect = lambda c: str(int(src.on)) if "OUTP?" in c else "0"
    b = object.__new__(next(v for v in vars(mod).values() if isinstance(v, type)
                            and (hasattr(v, "shutdown") or hasattr(v, "turn_off_output"))
                            and "ackend" in v.__name__))
    b.keithley = b.k2400 = b.k6221 = src
    b.k2182, b.last_current_a = None, 0.0
    (getattr(b, "shutdown", None) or b.turn_off_output)()
    assert (b.off_problem == "") is not stuck, b.off_problem
