"""Advanced Options frequency density for Frequency_Scan_E4980A_GUI
(issue #53 D).

The pure helpers and the GUI wiring are tested headless (GUI built with
__new__, real Figure + FigureCanvasAgg, no hardware). The real-Tk smoke
test opens the window and the dialog, so under pytest it only runs with
PICA_REAL_WINDOWS=1 (see conftest.py). Runnable with plain python too.
"""

import math
import os
import queue
import sys
from unittest.mock import MagicMock

import numpy as np
import pytest
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)  # plain-python run: use the repo copy

from pica.keysight import Frequency_Scan_E4980A_GUI as m  # noqa: E402

GUI = m.LCR_Freq_GUI

EXPECTED_HEADER = (
    "Frequency\tQ\tD\tG(1/Rp)\tB\tCp\tLp\tCs\tLs\tlZl\ttheta\tchi\t"
    "R(Rs)\ttheta(deg.)\tRp\t1/lZl\tOmega\tCp''\tCs''"
)

LEGACY = np.concatenate([
    np.arange(20, 1000, 10),
    np.arange(1000, 10000, 100),
    np.arange(10000, 100000, 1000),
    np.arange(100000, 1000000, 10000),
    np.arange(1000000, 2000001, 100000),
])


class _Var:
    """Tk-free stand-in for tk.StringVar."""

    def __init__(self, master=None, value=None):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class _Label:
    def __init__(self):
        self.text = None

    def config(self, **kw):
        self.text = kw.get("text", self.text)


class _Button:
    def __init__(self):
        self.state = "normal"

    def config(self, **kw):
        self.state = kw.get("state", self.state)


# ---------------------------------------------------------------------------
# a. default array is the legacy one
# ---------------------------------------------------------------------------

def test_default_sweep_is_the_standard_379_points():
    d = m.default_sweep_frequencies()
    assert d.ndim == 1 and len(d) == 379
    assert d[0] == 20 and d[-1] == 2_000_000
    assert np.array_equal(d, LEGACY)
    assert d.dtype == LEGACY.dtype  # integer Hz: :FREQ text unchanged
    assert np.all(np.diff(d) > 0)
    for lo, hi, step in ((20, 990, 10), (1000, 9900, 100),
                         (10000, 99000, 1000), (100000, 990000, 10000),
                         (1000000, 2000000, 100000)):
        seg = d[(d >= lo) & (d <= hi)]
        assert seg[0] == lo and seg[-1] == hi
        assert np.all(np.diff(seg) == step), (lo, hi)
    # a fresh array each call: mutating one never leaks into the next
    d[0] = 1
    assert m.default_sweep_frequencies()[0] == 20


def test_hardware_constants():
    assert m.FREQ_HW_MIN == 20.0
    assert m.FREQ_HW_MAX == 2_000_000.0
    assert m.MAX_SWEEP_POINTS == 10000
    assert set(m.FREQ_MODES) == {"default", "bands", "points_per_decade",
                                 "total_log", "total_linear"}
    assert m.DEFAULT_FREQ_CONFIG == {
        "mode": "default", "start_hz": 20.0, "stop_hz": 2_000_000.0,
        "points_per_decade": 20, "total_points": 100,
        "bands": m.DEFAULT_BANDS}


def test_gui_init_uses_default_sweep(monkeypatch):
    monkeypatch.setattr(m, "LCR_Backend", MagicMock())
    monkeypatch.setattr(m.atexit, "register", MagicMock())
    monkeypatch.setattr(m.tk, "StringVar", _Var)
    monkeypatch.setattr(GUI, "setup_styles", lambda self: None)
    monkeypatch.setattr(GUI, "create_widgets", lambda self: None)
    gui = GUI(MagicMock())
    assert np.array_equal(gui.sweep_frequencies, LEGACY)
    assert gui.freq_config == m.DEFAULT_FREQ_CONFIG
    assert gui.freq_config is not m.DEFAULT_FREQ_CONFIG  # own copy
    assert gui._freq_summary_text() == \
        "Sweep: Default (379 pts, 20 Hz - 2 MHz)"


def test_default_freq_scpi_text_unchanged():
    # The worker iterates a tuple snapshot; each element must format
    # as integer Hz (":FREQ 20", not 20.0).
    snap = tuple(m.default_sweep_frequencies())
    assert [f":FREQ {f}" for f in snap] == [f":FREQ {f}" for f in LEGACY]
    assert f":FREQ {snap[0]}" == ":FREQ 20"
    assert f":FREQ {snap[-1]}" == ":FREQ 2000000"


# ---------------------------------------------------------------------------
# b. build_frequency_array
# ---------------------------------------------------------------------------

def test_default_mode_ignores_other_args():
    a = m.build_frequency_array("default", 100, 200, 3, 7)
    assert np.array_equal(a, LEGACY)
    assert np.array_equal(m.build_frequency_array(), LEGACY)
    # even out-of-range custom values are irrelevant in default mode
    assert len(m.build_frequency_array("default", 1, 1e9, 0, 0)) == 379


def _check_common(a, start, stop):
    assert isinstance(a, np.ndarray) and a.ndim == 1
    assert a.dtype == float
    assert a[0] == start and a[-1] == stop
    assert np.all(np.isfinite(a)) and np.all(a > 0)
    if len(a) > 1:
        assert np.all(np.diff(a) > 0)


@pytest.mark.parametrize("ppd, n", [(1, 6), (5, 26), (10, 51), (20, 101),
                                    (50, 251)])
def test_points_per_decade_full_range(ppd, n):
    a = m.build_frequency_array("points_per_decade", 20, 2e6, ppd)
    assert len(a) == n
    _check_common(a, 20.0, 2e6)
    ratios = a[1:] / a[:-1]
    assert np.allclose(ratios, 10 ** (1 / ppd))  # log-uniform


def test_points_per_decade_sub_decade_and_rounding():
    a = m.build_frequency_array("points_per_decade", 1000, 5000, 10)
    # log10(5) * 10 = 6.99 -> 7 intervals -> 8 points
    assert len(a) == 8
    _check_common(a, 1000.0, 5000.0)
    # tiny span still gives both endpoints
    b = m.build_frequency_array("points_per_decade", 1000, 1001, 1)
    assert list(b) == [1000.0, 1001.0]


def test_points_per_decade_single_point():
    a = m.build_frequency_array("points_per_decade", 1e3, 1e3, 20)
    assert list(a) == [1000.0]


@pytest.mark.parametrize("n", [2, 3, 100, 377, 10000])
def test_total_log(n):
    a = m.build_frequency_array("total_log", 20, 2e6, total_points=n)
    assert len(a) == n
    _check_common(a, 20.0, 2e6)
    assert np.allclose(np.diff(np.log10(a)), 5 / (n - 1))


@pytest.mark.parametrize("n", [2, 50, 1001])
def test_total_linear(n):
    a = m.build_frequency_array("total_linear", 100, 1e6, total_points=n)
    assert len(a) == n
    _check_common(a, 100.0, 1e6)
    assert np.allclose(np.diff(a), (1e6 - 100) / (n - 1))


@pytest.mark.parametrize("mode", ["total_log", "total_linear"])
def test_total_modes_single_point(mode):
    assert list(m.build_frequency_array(mode, 5e4, 5e4, total_points=1)) \
        == [5e4]
    assert list(m.build_frequency_array(mode, 5e4, 5e4, total_points=9)) \
        == [5e4]


def test_hardware_edges_and_string_numbers_accepted():
    a = m.build_frequency_array("total_log", 20, 2e6, total_points=5)
    assert a[0] == 20.0 and a[-1] == 2e6
    b = m.build_frequency_array("total_linear", "20", "2e6", 20, "4")
    assert list(b) == [20.0, 666680.0, 1333340.0, 2e6]
    c = m.build_frequency_array("points_per_decade", 20, 200, 10.0)
    assert len(c) == 11


@pytest.mark.parametrize("kwargs, msg", [
    (dict(mode="bogus"), "Unknown frequency mode"),
    (dict(mode="total_log", start_hz=19.99), "outside"),
    (dict(mode="total_log", stop_hz=2_000_001), "outside"),
    (dict(mode="total_linear", start_hz=0), "outside"),
    (dict(mode="total_linear", start_hz=-100), "outside"),
    (dict(mode="total_log", start_hz=1e4, stop_hz=1e3), "not be above"),
    (dict(mode="points_per_decade", points_per_decade=0), "at least 1"),
    (dict(mode="points_per_decade", points_per_decade=-5), "at least 1"),
    (dict(mode="points_per_decade", points_per_decade=2.5), "whole"),
    (dict(mode="points_per_decade", points_per_decade=True), "whole"),
    (dict(mode="points_per_decade", points_per_decade=2001),
     "more than 10000"),
    (dict(mode="points_per_decade", points_per_decade=10 ** 400),
     "more than 10000"),
    (dict(mode="total_log", total_points=1), "at least 2"),
    (dict(mode="total_linear", total_points=0), "at least 1"),
    (dict(mode="total_log", total_points=10001), "at most 10000"),
    (dict(mode="total_linear", total_points=10 ** 9), "at most 10000"),
    (dict(mode="total_log", start_hz=float("nan")), "finite"),
    (dict(mode="total_log", stop_hz=float("inf")), "finite"),
    (dict(mode="total_linear", start_hz=None), "number"),
    (dict(mode="total_linear", start_hz="abc"), "number"),
    (dict(mode="total_linear", start_hz=True), "number"),
    (dict(mode="total_log", total_points=float("nan")), "whole"),
    (dict(mode="total_linear", start_hz=20, stop_hz=20.000000000001,
          total_points=10000), "too close"),
])
def test_rejections(kwargs, msg):
    with pytest.raises(ValueError, match=msg):
        m.build_frequency_array(**kwargs)


def test_points_per_decade_at_cap_is_allowed():
    # 5 decades * 1999 = 9995 intervals -> 9996 points <= 10000
    a = m.build_frequency_array("points_per_decade", 20, 2e6, 1999)
    assert len(a) == 9996


# ---------------------------------------------------------------------------
# c. formatting helpers
# ---------------------------------------------------------------------------

def test_summary_examples():
    cases = [
        ({"mode": "default"}, m.default_sweep_frequencies(),
         "Default (379 pts, 20 Hz - 2 MHz)"),
        ({"mode": "points_per_decade", "points_per_decade": 20},
         m.build_frequency_array("points_per_decade", 20, 2e6, 20),
         "Custom log 20 pts/dec (101 pts, 20 Hz - 2 MHz)"),
        ({"mode": "total_log", "total_points": 100},
         m.build_frequency_array("total_log", 20, 2e6, total_points=100),
         "Custom log 100 pts (20 Hz - 2 MHz)"),
        ({"mode": "total_linear", "total_points": 50},
         m.build_frequency_array("total_linear", 100, 1e6, total_points=50),
         "Custom linear 50 pts (100 Hz - 1 MHz)"),
        ({"mode": "total_log"}, [1500.0], "Custom log 1 pt (1.5 kHz)"),
        ({"mode": "total_linear"}, [], "Custom linear 0 pts"),
    ]
    for cfg, freqs, expected in cases:
        assert m.format_sweep_summary(cfg, freqs) == expected


@pytest.mark.parametrize("mode", list(m.FREQ_MODES) + ["weird"])
def test_summary_is_ascii_for_every_mode(mode):
    cfg = dict(m.DEFAULT_FREQ_CONFIG, mode=mode, start_hz=31.6,
               stop_hz=1.23456e6)
    try:
        freqs = m.build_from_config(cfg)
    except ValueError:
        freqs = [31.6, 1.23456e6]
    text = m.format_sweep_summary(cfg, freqs)
    text.encode("ascii")  # raises if any non-ASCII sneaks in
    text.encode("cp1252")
    assert text and "\n" not in text
    assert m.format_sweep_summary(None, []).isascii()


def test_mode_labels_and_hz_formatting():
    for text in m.FREQ_MODES.values():
        assert text.isascii()
    assert m.FREQ_MODES["default"] == "Default (379 pts, 20 Hz - 2 MHz)"
    assert m.format_hz(20) == "20 Hz"
    assert m.format_hz(999.5) == "999.5 Hz"
    assert m.format_hz(1000) == "1 kHz"
    assert m.format_hz(31622.7766) == "31.6228 kHz"
    assert m.format_hz(2e6) == "2 MHz"


def test_measuring_readout():
    assert m.format_freq_readout(np.int64(40)) == "40 Hz"
    assert m.format_freq_readout(1000) == "1,000 Hz"
    assert m.format_freq_readout(2e6) == "2,000,000 Hz"
    assert m.format_freq_readout(31.6227766) == "31.62 Hz"
    assert m.format_freq_readout(12345.678) == "12,345.68 Hz"


def test_parse_freq_inputs():
    cfg = m.parse_freq_inputs("points_per_decade", " 20 ", "2e6", "10",
                              "junk-ignored")
    assert cfg == {"mode": "points_per_decade", "start_hz": 20.0,
                   "stop_hz": 2e6, "points_per_decade": 10,
                   "total_points": 100, "bands": m.DEFAULT_BANDS}
    cfg = m.parse_freq_inputs("total_linear", "1e2", "1E6", "junk", "50")
    assert cfg["total_points"] == 50 and cfg["start_hz"] == 100.0
    # default mode never reads the (disabled) fields and keeps the
    # previous custom values for next time
    prev = {"mode": "total_log", "start_hz": 500.0, "stop_hz": 5e5,
            "points_per_decade": 7, "total_points": 33}
    cfg = m.parse_freq_inputs("default", "x", "y", "z", "w", fallback=prev)
    assert cfg == dict(prev, mode="default", bands=m.DEFAULT_BANDS)
    for args, msg in (
            (("total_log", "", "2e6", "", "10"), "Start frequency"),
            (("total_log", "20", "2 MHz", "", "10"), "Stop frequency"),
            (("total_log", "20", "inf", "", "10"), "finite"),
            (("points_per_decade", "20", "2e6", "1.5", ""), "whole"),
            (("total_log", "20", "2e6", "", "ten"), "whole"),
            (("nope", "20", "2e6", "1", "1"), "Unknown")):
        with pytest.raises(ValueError, match=msg):
            m.parse_freq_inputs(*args)


# ---------------------------------------------------------------------------
# d. GUI wiring (headless)
# ---------------------------------------------------------------------------

def _make_gui(tmp_path):
    gui = GUI.__new__(GUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.is_running = False
    gui._stopping = False
    gui._close_after_stop = False
    gui.freq_config = dict(m.DEFAULT_FREQ_CONFIG)
    gui.sweep_frequencies = m.default_sweep_frequencies()
    gui._advanced_win = None
    gui.lbl_freq_summary = _Label()
    gui.lbl_current_freq = MagicMock()
    gui.advanced_button = _Button()
    gui.start_button = _Button()
    gui.stop_button = _Button()
    gui.scan_button = _Button()
    gui.progress_bar = MagicMock()
    gui.sweep_index = 0
    gui.data_storage = m.new_data_storage()
    gui.y_scale_var = _Var(value="auto")
    gui.top_y_var = _Var(value=m.DEFAULT_TOP_Y)
    gui.bottom_y_var = _Var(value=m.DEFAULT_BOTTOM_Y)
    gui._decade_ylims = {}
    gui._plotted_columns = {}
    fig = Figure()
    gui.figure = fig
    gui.ax_cp, gui.ax_g = fig.subplots(2, 1)
    gui.line_cp, = gui.ax_cp.plot([], [])
    gui.line_g, = gui.ax_g.plot([], [])
    gui.canvas = FigureCanvasAgg(fig)
    gui.canvas.draw_idle = MagicMock()
    gui.data_queue = queue.Queue()
    gui.stop_event = MagicMock(is_set=lambda: False)
    gui.backend = MagicMock()
    gui.lcr_combobox = MagicMock(get=lambda: "GPIB0::17::INSTR  ->  E4980A")
    gui.entries = {k: MagicMock(get=lambda v=v: v) for k, v in {
        "sample_name": "S1", "ac_bias": "1", "dc_bias": "0",
        "delay": "0.1"}.items()}
    gui.aper_combobox = MagicMock(get=lambda: "MED")
    gui.cable_len_combobox = MagicMock(get=lambda: "1")
    gui.var_alc = MagicMock(get=lambda: True)
    gui.var_corr = MagicMock(get=lambda: False)
    gui.file_location_path = str(tmp_path)
    return gui


def test_apply_freq_config_updates_everything(tmp_path):
    gui = _make_gui(tmp_path)
    cfg = {"mode": "points_per_decade", "start_hz": 20.0,
           "stop_hz": 2e6, "points_per_decade": 20, "total_points": 100}
    freqs = gui.apply_freq_config(cfg)
    assert len(freqs) == 101
    assert np.array_equal(gui.sweep_frequencies, freqs)
    assert gui.freq_config == dict(cfg, bands=m.DEFAULT_BANDS)
    assert gui.lbl_freq_summary.text == \
        "Sweep: Custom log 20 pts/dec (101 pts, 20 Hz - 2 MHz)"
    gui.log.assert_called_with("Frequency sweep updated: "
                               "Custom log 20 pts/dec (101 pts, 20 Hz - 2 MHz)")

    # partial config is completed from the defaults
    gui.apply_freq_config({"mode": "total_linear", "start_hz": 100,
                           "stop_hz": 1e6, "total_points": 50})
    assert gui.freq_config["points_per_decade"] == 20
    assert gui.lbl_freq_summary.text == \
        "Sweep: Custom linear 50 pts (100 Hz - 1 MHz)"

    # back to default restores the exact legacy array
    gui.apply_freq_config({"mode": "default"})
    assert np.array_equal(gui.sweep_frequencies, LEGACY)
    assert gui.lbl_freq_summary.text == \
        "Sweep: Default (379 pts, 20 Hz - 2 MHz)"


def test_apply_freq_config_invalid_or_running_changes_nothing(tmp_path):
    gui = _make_gui(tmp_path)
    before_cfg = dict(gui.freq_config)
    before_freqs = gui.sweep_frequencies
    with pytest.raises(ValueError):
        gui.apply_freq_config({"mode": "total_log", "start_hz": 5})
    gui.is_running = True
    with pytest.raises(RuntimeError):
        gui.apply_freq_config({"mode": "total_log"})
    gui.is_running = False
    gui._stopping = True
    with pytest.raises(RuntimeError):
        gui.apply_freq_config({"mode": "total_log"})
    assert gui.freq_config == before_cfg
    assert gui.sweep_frequencies is before_freqs
    assert gui.lbl_freq_summary.text is None
    gui.log.assert_not_called()


def _run_sweep(gui, monkeypatch):
    monkeypatch.setattr(m.threading, "Thread", MagicMock())
    monkeypatch.setattr(m.messagebox, "showerror", MagicMock())
    gui.start_sweep()
    m.messagebox.showerror.assert_not_called()


def _model(f):
    z = 1e6 / (1 + 1j * 2 * math.pi * f * 1e6 * 1e-10)
    return z.real, z.imag, 0


def test_custom_sweep_header_rows_and_snapshot(tmp_path, monkeypatch):
    gui = _make_gui(tmp_path)
    gui.apply_freq_config({"mode": "total_log", "start_hz": 20,
                           "stop_hz": 2e6, "total_points": 11})
    expected = list(gui.sweep_frequencies)
    _run_sweep(gui, monkeypatch)

    assert gui.advanced_button.state == "disabled"
    assert gui.progress_bar.__setitem__.call_args_list[-1].args == \
        ("maximum", 11)
    assert gui._active_sweep_frequencies == tuple(expected)

    # Changing the GUI's array after Start cannot alter the running sweep.
    gui.sweep_frequencies = np.array([1e3])
    gui.backend.perform_measurement.side_effect = \
        lambda f, delay: _model(f)
    gui._sweep_loop()
    items = []
    while not gui.data_queue.empty():
        items.append(gui.data_queue.get_nowait())
    assert items[-1][0] == "DONE"
    measured = [it[0] for it in items[:-1]]
    assert measured == expected
    assert [c.args[0] for c in
            gui.backend.perform_measurement.call_args_list] == expected
    for f, r, x, st, _ in items[:-1]:
        gui._process_sweep_point(f, r, x, st)

    with open(gui.data_filepath, encoding="utf-8") as fh:
        text = fh.read()
    text.encode("ascii")
    lines = text.splitlines()
    assert lines[0].startswith("# Sample: S1 | ")
    assert lines[1].startswith("# ALC: True | ")
    assert lines[2] == "# Sweep: Custom log 11 pts (20 Hz - 2 MHz)"
    assert lines[3] == EXPECTED_HEADER == GUI.DATA_HEADER
    rows = lines[4:]
    assert len(rows) == 11
    for f, row in zip(expected, rows):
        cols = row.split("\t")
        assert len(cols) == 19
        assert cols[0] == f"{f:.6E}"


def test_default_sweep_header_line(tmp_path, monkeypatch):
    gui = _make_gui(tmp_path)
    _run_sweep(gui, monkeypatch)
    with open(gui.data_filepath, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    assert lines[2] == "# Sweep: Default (379 pts, 20 Hz - 2 MHz)"
    assert lines[3] == EXPECTED_HEADER
    assert gui._active_sweep_frequencies == tuple(LEGACY)


def test_start_disables_and_finalize_reenables_advanced(tmp_path,
                                                        monkeypatch):
    gui = _make_gui(tmp_path)
    dialog = MagicMock()
    gui._advanced_win = dialog
    _run_sweep(gui, monkeypatch)
    assert gui.advanced_button.state == "disabled"
    assert gui.scan_button.state == "disabled"
    dialog.destroy.assert_called_once()  # open dialog closed at Start
    assert gui._advanced_win is None
    assert gui._open_advanced_options() is None  # locked while running

    monkeypatch.setattr(m.messagebox, "showinfo", MagicMock())
    gui.is_running = False
    gui._finalize_stop("done")
    assert gui.advanced_button.state == "normal"
    assert gui.start_button.state == "normal"
    assert gui.scan_button.state == "normal"


def test_failed_start_leaves_advanced_enabled(tmp_path, monkeypatch):
    gui = _make_gui(tmp_path)
    gui.file_location_path = ""  # required field missing
    monkeypatch.setattr(m.messagebox, "showerror", MagicMock())
    gui.start_sweep()
    m.messagebox.showerror.assert_called_once()
    assert gui.advanced_button.state == "normal"


def test_poll_queue_readout(tmp_path):
    gui = _make_gui(tmp_path)
    gui.data_filepath = str(tmp_path / "x.txt")
    gui.is_running = True
    for f in (np.int64(1000), 31.6227766):
        r, x, st = _model(f)
        gui.data_queue.put((f, r, x, st, 0))
        gui._poll_queue()
    texts = [c.kwargs["text"] for c in
             gui.lbl_current_freq.config.call_args_list]
    assert texts == ["Measuring: 1,000 Hz", "Measuring: 31.62 Hz"]


# ---------------------------------------------------------------------------
# e. real Tk smoke test (PICA_REAL_WINDOWS=1 under pytest)
# ---------------------------------------------------------------------------

def test_real_tk_window_and_dialog(monkeypatch):
    import tkinter as tk

    monkeypatch.setattr(m, "LCR_Backend", MagicMock())
    monkeypatch.setattr(m.atexit, "register", MagicMock())
    errors = []
    showerror = MagicMock()
    monkeypatch.setattr(m.messagebox, "showerror", showerror)

    try:
        root = tk.Tk()
    except tk.TclError as e:  # no display / broken Tcl install
        pytest.skip(f"no usable Tk: {e}")
    root.report_callback_exception = \
        lambda *exc: errors.append(exc)
    try:
        root.geometry("1300x850")
        gui = GUI(root)
        root.update()
        assert np.array_equal(gui.sweep_frequencies, LEGACY)
        assert str(gui.advanced_button.cget("text")) == "Advanced Options..."
        assert str(gui.advanced_button.cget("state")) == "normal"
        assert gui.lbl_freq_summary.cget("text") == \
            "Sweep: Default (379 pts, 20 Hz - 2 MHz)"
        # The new row must not widen the left panel (no clipping at the
        # 1300 px minimum width): same requested width without it.
        panel = gui.left_scrollable_frame
        width_with = panel.winfo_reqwidth()
        gui.advanced_button.grid_remove()
        gui.lbl_freq_summary.grid_remove()
        root.update()
        assert panel.winfo_reqwidth() == width_with
        gui.advanced_button.grid()
        gui.lbl_freq_summary.grid()
        root.update()
        assert gui.main_pane.sashpos(0) >= width_with

        win = gui._open_advanced_options()
        root.update()
        assert win.title() == "Advanced Options - Frequency Sweep"
        assert gui._open_advanced_options() is win  # no duplicate dialog
        tops = [w for w in root.winfo_children()
                if isinstance(w, tk.Toplevel)]
        assert tops == [win]
        e = gui._adv_entries
        assert all(str(x.cget("state")) == "disabled" for x in e.values())
        assert gui._adv_preview.cget("text").startswith("Points: 379")

        v = gui._adv_vars
        v["mode"].set("points_per_decade")
        root.update()
        assert str(e["points_per_decade"].cget("state")) == "normal"
        assert str(e["total_points"].cget("state")) == "disabled"
        assert str(e["start_hz"].cget("state")) == "normal"
        assert "Points: 101" in gui._adv_preview.cget("text")
        assert "..." in gui._adv_preview.cget("text")

        v["start_hz"].set("5")
        root.update()
        assert gui._adv_preview.cget("text").startswith("Invalid:")
        assert not gui._apply_advanced_options()  # stays open
        showerror.assert_called_once()
        assert gui._advanced_win is win and win.winfo_exists()

        gui._close_advanced_options()  # Cancel
        root.update()
        assert gui.freq_config == m.DEFAULT_FREQ_CONFIG
        assert np.array_equal(gui.sweep_frequencies, LEGACY)

        win = gui._open_advanced_options()
        v = gui._adv_vars
        v["mode"].set("total_linear")
        v["start_hz"].set("1e2")
        v["stop_hz"].set("1e6")
        v["total_points"].set("50")
        root.update()
        assert str(gui._adv_entries["points_per_decade"].cget("state")) \
            == "disabled"
        assert gui._apply_advanced_options()
        root.update()
        assert gui._advanced_win is None and not win.winfo_exists()
        assert gui.freq_config["mode"] == "total_linear"
        assert len(gui.sweep_frequencies) == 50
        assert gui.lbl_freq_summary.cget("text") == \
            "Sweep: Custom linear 50 pts (100 Hz - 1 MHz)"

        gui._open_advanced_options()
        gui._reset_advanced_options()
        root.update()
        assert gui._adv_vars["mode"].get() == "default"
        assert gui._adv_preview.cget("text").startswith("Points: 379")
        assert gui._apply_advanced_options()
        assert np.array_equal(gui.sweep_frequencies, LEGACY)
        root.update()

        # Custom bands: table is prefilled with the default bands and
        # only editable in bands mode.
        gui._open_advanced_options()
        bv, be = gui._adv_band_vars, gui._adv_band_entries
        assert len(bv) == m.MAX_BANDS
        assert [x.get() for x in bv[0]] == ["20", "1000", "10"]
        assert [x.get() for x in bv[5]] == ["", "", ""]
        assert all(str(x.cget("state")) == "disabled" for x in be)
        gui._adv_vars["mode"].set("bands")
        root.update()
        assert all(str(x.cget("state")) == "normal" for x in be)
        assert gui._adv_preview.cget("text").startswith("Points: 379")
        for row in bv:
            for x in row:
                x.set("")
        for x, t in zip(bv[0], ("20", "100", "10")):
            x.set(t)
        for x, t in zip(bv[2], ("1e3", "3e3", "1000")):  # gap row ignored
            x.set(t)
        root.update()
        assert gui._adv_preview.cget("text").startswith("Points: 12")
        assert gui._apply_advanced_options()
        root.update()
        assert list(gui.sweep_frequencies) == [
            20, 30, 40, 50, 60, 70, 80, 90, 100, 1000, 2000, 3000]
        assert gui.lbl_freq_summary.cget("text") == (
            "Sweep: Custom bands 20 Hz-100 Hz/10 Hz; "
            "1 kHz-3 kHz/1 kHz (12 pts, 20 Hz - 3 kHz)")
        win = gui._open_advanced_options()  # reopens with saved bands
        assert [x.get() for x in gui._adv_band_vars[1]] == ["1000", "3000",
                                                           "1000"]
        gui._reset_advanced_options()
        assert [x.get() for x in gui._adv_band_vars[4]] == [
            "1000000", "2000000", "100000"]
        gui._close_advanced_options()
        root.update()
        assert errors == []
    finally:
        root.destroy()


# ---------------------------------------------------------------------------
# Custom bands (From - To, Step)
# ---------------------------------------------------------------------------

def test_default_bands_reproduce_default_sweep_exactly():
    arr = m.build_frequency_array("bands", bands=m.DEFAULT_BANDS)
    assert np.array_equal(arr, LEGACY)
    assert arr.dtype.kind == "i"  # ":FREQ 20", not 20.0
    assert [f":FREQ {f}" for f in tuple(arr)] == \
        [f":FREQ {f}" for f in LEGACY]
    assert np.array_equal(m.build_frequency_array("bands"), LEGACY)
    assert np.array_equal(m.build_from_config(
        dict(m.DEFAULT_FREQ_CONFIG, mode="bands")), LEGACY)


def test_bands_step_overlap_and_order():
    # To kept even when the step overshoots it; overlaps measured once;
    # bands may be entered in any order.
    arr = m.build_band_frequencies([(1000, 1250, 100), (20, 50, 10),
                                    (40, 60, 10)])
    assert list(arr) == [20, 30, 40, 50, 60, 1000, 1100, 1200, 1250]
    assert list(m.build_band_frequencies([(500, 500, 10)])) == [500]
    frac = m.build_band_frequencies([(20, 21, 0.1)])
    assert len(frac) == 11 and frac.dtype.kind == "f"
    assert frac[-1] == 21.0 and np.all(np.diff(frac) > 0)


@pytest.mark.parametrize("bands,msg", [
    ([], "at least one band"),
    ([(10, 100, 10)], "outside the E4980A range"),
    ([(20, 3e6, 10)], "outside the E4980A range"),
    ([(100, 20, 10)], "From must not be above To"),
    ([(20, 100, 0)], "Step must be above 0"),
    ([(20, 100, -5)], "Step must be above 0"),
    ([(20, 100, "x")], "Step must be a number"),
    ([(20, 2e6, 1)], "more than 10000 points"),
    ([(20, 100)], "needs From, To and Step"),
    ([(20, 30, 10)] * 11, "At most 10 bands"),
])
def test_bands_rejections(bands, msg):
    with pytest.raises(ValueError, match=msg):
        m.build_band_frequencies(bands)


def test_parse_band_rows():
    cfg = m.parse_freq_inputs(
        "bands", "", "", "", "",
        band_texts=[["20", "100", "10"], ["", " ", ""], [" 1e3", "2e3 ",
                                                          "500"]])
    assert cfg["mode"] == "bands"
    assert cfg["bands"] == ((20.0, 100.0, 10.0), (1000.0, 2000.0, 500.0))
    with pytest.raises(ValueError, match="row 1: fill in"):
        m.parse_freq_inputs("bands", "", "", "", "",
                            band_texts=[["20", "", "10"]])
    with pytest.raises(ValueError, match="at least one band"):
        m.parse_freq_inputs("bands", "", "", "", "",
                            band_texts=[["", "", ""]])
    with pytest.raises(ValueError, match="Band row 1 Step must be a number"):
        m.parse_freq_inputs("bands", "", "", "", "",
                            band_texts=[["20", "100", "ten"]])


def test_bands_summary_is_ascii():
    cfg = dict(m.DEFAULT_FREQ_CONFIG, mode="bands",
               bands=((20, 100, 10), (1000, 2e6, 1e5)))
    text = m.format_sweep_summary(cfg, m.build_from_config(cfg))
    assert text == ("Custom bands 20 Hz-100 Hz/10 Hz; 1 kHz-2 MHz/100 kHz "
                    "(30 pts, 20 Hz - 2 MHz)")
    text.encode("ascii")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
