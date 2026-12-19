"""Selectable live Y-axis columns for Frequency_Scan_E4980A_GUI (issue #53 D).

Headless: real Figure + FigureCanvasAgg, no Tk root, no pyplot, no
hardware. The GUI object is built with __new__ and only the attributes
the plot/save path touches. Runnable with pytest or plain python.
"""

import math
import os
import sys
from types import SimpleNamespace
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

EXPECTED_LABELS = {
    "Q": "Quality Factor, Q",
    "D": "Dissipation Factor, D",
    "G(1/Rp)": "Conductance, G (S)",
    "B": "Susceptance, B (S)",
    "Cp": "Capacitance, Cp (F)",
    "Lp": "Inductance, Lp (H)",
    "Cs": "Series Capacitance, Cs (F)",
    "Ls": "Series Inductance, Ls (H)",
    "lZl": "Impedance Magnitude, |Z| (Ω)",
    "theta": "Phase Angle, θ (rad)",
    "chi": "Reactance, X (Ω)",
    "R(Rs)": "Series Resistance, Rs (Ω)",
    "theta(deg.)": "Phase Angle, θ (deg)",
    "Rp": "Parallel Resistance, Rp (Ω)",
    "1/lZl": "Admittance Magnitude, |Y| (S)",
    "Omega": "Angular Frequency, ω (rad/s)",
    "Cp''": "Imaginary Capacitance, Cp'' (F)",
    "Cs''": "Series Imaginary Capacitance, Cs'' (F)",
}

FREQS = [40.0, 100.0, 1e3, 1e4, 1e5, 1e6, 2e6]


class _Var:
    """Tk-free stand-in for tk.StringVar."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def _make_gui(tmp_path, scale="auto", name="scan.txt"):
    gui = GUI.__new__(GUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.progress_bar = MagicMock()
    gui.sweep_index = 0
    gui.data_storage = m.new_data_storage()
    gui.y_scale_var = _Var(scale)
    gui.top_y_var = _Var(m.DEFAULT_TOP_Y)
    gui.bottom_y_var = _Var(m.DEFAULT_BOTTOM_Y)
    gui._decade_ylims = {}
    gui._plotted_columns = {}
    fig = Figure()
    gui.figure = fig
    gui.ax_cp, gui.ax_g = fig.subplots(2, 1)
    gui.ax_cp.set_xscale("log")
    gui.ax_g.set_xscale("log")
    gui.line_cp, = gui.ax_cp.plot([], [])
    gui.line_g, = gui.ax_g.plot([], [])
    gui.canvas = FigureCanvasAgg(fig)
    # Agg's draw_idle renders synchronously; stub it (still asserted) and
    # render explicitly with canvas.draw() where a test needs it.
    gui.canvas.draw_idle = MagicMock()
    gui.data_filepath = str(tmp_path / name)
    with open(gui.data_filepath, "w", encoding="utf-8") as f:
        f.write(GUI.DATA_HEADER + "\n")
    return gui


def _parallel_rc(f, rp=1e6, c=1e-10):
    """R, X of Rp || C: capacitive, X < 0 everywhere."""
    z = rp / (1 + 1j * 2 * math.pi * f * rp * c)
    return z.real, z.imag


def _series_rlc(f, r=50.0, l_h=1e-3, c=1e-9):
    """R, X of series R-L-C: X changes sign near 159 kHz."""
    w = 2 * math.pi * f
    return r, w * l_h - 1.0 / (w * c)


def _feed(gui, model, freqs=FREQS):
    for f in freqs:
        r, x = model(f)
        gui._process_sweep_point(f, r, x, 0)
    gui._update_sweep_plot()


def _select(gui, top=None, bottom=None):
    if top is not None:
        gui.top_y_var.set(top)
    if bottom is not None:
        gui.bottom_y_var.set(bottom)
    gui._on_y_column_change()


def _finite(values):
    return [v for v in values if math.isfinite(v)]


def _ylim_covers(ax, values):
    lo, hi = ax.get_ylim()
    assert math.isfinite(lo) and math.isfinite(hi)
    vals = _finite(values)
    if ax.get_yscale() == "log":
        vals = [v for v in vals if v > 0]
    for v in vals:
        assert lo <= v <= hi, (v, lo, hi)


# ---------------------------------------------------------------------------
# a. column table
# ---------------------------------------------------------------------------

def test_plot_columns_match_data_header_in_order():
    assert GUI.DATA_HEADER == EXPECTED_HEADER  # saved format untouched
    header_cols = GUI.DATA_HEADER.split("\t")[1:]
    assert len(header_cols) == 18
    assert list(m.PLOT_COLUMN_NAMES) == header_cols
    assert [c[0] for c in m.PLOT_COLUMNS] == header_cols
    assert [c[1] for c in m.PLOT_COLUMNS] == list(range(18))
    for name, idx, label in m.PLOT_COLUMNS:
        assert label.strip()
        assert m.PLOT_COLUMN_INDEX[name] == idx
        assert m.PLOT_COLUMN_LABELS[name] == label
        assert m.PLOT_COLUMN_BY_LABEL[label] == name
    assert m.PLOT_COLUMN_LABELS == EXPECTED_LABELS
    assert len(set(m.PLOT_COLUMN_LABELS.values())) == 18  # unambiguous


def test_new_data_storage_aliases_and_clear():
    ds = m.new_data_storage()
    for name in m.PLOT_COLUMN_NAMES:
        assert ds[name] == []
    for key in ("freq", "status"):
        assert ds[key] == []
    assert ds["cp"] is ds["Cp"]
    assert ds["g"] is ds["G(1/Rp)"]
    assert ds["rs"] is ds["R(Rs)"]
    assert ds["rp"] is ds["Rp"]
    ds["Cp"].append(1.0)
    ds["freq"].append(40.0)
    for key in ds:  # the exact loop start_sweep uses
        ds[key].clear()
    assert all(v == [] for v in ds.values())
    assert ds["cp"] is ds["Cp"]  # alias survives clearing


# ---------------------------------------------------------------------------
# b. every column stored, legacy keys intact, file unchanged
# ---------------------------------------------------------------------------

def test_process_point_stores_all_columns_and_writes_unchanged_file(tmp_path):
    gui = _make_gui(tmp_path)
    points = [(f, *_parallel_rc(f)) for f in FREQS[:4]]
    points += [(f, *_series_rlc(f)) for f in FREQS[4:]]
    expected_rows = []
    for i, (f, r, x) in enumerate(points):
        gui._process_sweep_point(f, r, x, status=i % 2)
        calc = GUI.calculate_impedance_parameters(gui, f, r, x)
        expected_rows.append("\t".join(f"{v:.6E}" for v in [f] + calc))
        for name, idx, _ in m.PLOT_COLUMNS:
            assert gui.data_storage[name][-1] == calc[idx], name

    n = len(points)
    assert gui.data_storage["freq"] == [p[0] for p in points]
    assert gui.data_storage["status"] == [i % 2 for i in range(n)]
    for name in m.PLOT_COLUMN_NAMES:
        assert len(gui.data_storage[name]) == n, name
    ds = gui.data_storage
    assert ds["cp"] is ds["Cp"] and ds["cp"] == [
        GUI.calculate_impedance_parameters(gui, *p)[4] for p in points]
    assert ds["g"] is ds["G(1/Rp)"] and ds["g"] == [
        GUI.calculate_impedance_parameters(gui, *p)[2] for p in points]
    assert ds["rs"] is ds["R(Rs)"] and ds["rs"] == [p[1] for p in points]
    assert ds["rp"] is ds["Rp"] and ds["rp"] == [
        GUI.calculate_impedance_parameters(gui, *p)[13] for p in points]

    with open(gui.data_filepath, encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert lines[0] == EXPECTED_HEADER
    assert lines[1:] == expected_rows
    for line in lines[1:]:
        assert len(line.split("\t")) == 19


def test_calc_error_point_saves_nan_and_plots_cleanly(tmp_path, monkeypatch):
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc, FREQS[:3])

    def boom(*_args):
        raise ZeroDivisionError("bad point")

    monkeypatch.setattr(gui, "calculate_impedance_parameters", boom)
    gui._process_sweep_point(1e4, 1.0, -1.0, 0)
    monkeypatch.undo()
    _feed(gui, _parallel_rc, FREQS[4:])

    assert len(gui.data_storage["freq"]) == 7
    for name in m.PLOT_COLUMN_NAMES:
        assert math.isnan(gui.data_storage[name][3])
    with open(gui.data_filepath, encoding="utf-8") as f:
        nan_row = f.read().splitlines()[4]
    assert nan_row.split("\t") == ["1.000000E+04"] + ["NAN"] * 18

    for top, bottom in (("lZl", "chi"), ("Cp", "theta(deg.)")):
        _select(gui, top, bottom)
        _ylim_covers(gui.ax_cp, gui.data_storage[top])
        _ylim_covers(gui.ax_g, gui.data_storage[bottom])


def test_inf_values_do_not_break_scaling(tmp_path):
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc)
    gui.data_storage["Q"][2] = float("inf")
    gui.data_storage["chi"][3] = float("-inf")
    for mode in ("auto", "log", "linear"):
        gui.y_scale_var.set(mode)
        gui._decade_ylims.clear()
        _select(gui, "Q", "chi")
        _ylim_covers(gui.ax_cp, gui.data_storage["Q"])
        _ylim_covers(gui.ax_g, gui.data_storage["chi"])
        assert gui.ax_g.get_yscale() == "linear"  # chi all negative


# ---------------------------------------------------------------------------
# c. defaults and UI wiring
# ---------------------------------------------------------------------------

def test_default_selection_and_labels(tmp_path):
    assert m.DEFAULT_TOP_Y == "Cp"
    assert m.DEFAULT_BOTTOM_Y == "G(1/Rp)"
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc)
    assert gui.ax_cp.get_ylabel() == "Capacitance, Cp (F)"
    assert gui.ax_g.get_ylabel() == "Conductance, G (S)"
    assert list(gui.line_cp.get_ydata()) == gui.data_storage["cp"]
    assert list(gui.line_g.get_ydata()) == gui.data_storage["g"]
    assert list(gui.line_cp.get_xdata()) == FREQS


class _FakeWidget:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.bindings = {}
        self.text = ""

    def pack(self, *a, **k):
        pass

    def bind(self, seq, func):
        self.bindings[seq] = func

    def set(self, text):
        self.text = text

    def get(self):
        return self.text

    def configure(self, *a, **k):
        pass


def test_create_graph_frame_builds_always_enabled_selectors(tmp_path,
                                                            monkeypatch):
    combos = []

    def combobox(*args, **kwargs):
        w = _FakeWidget(*args, **kwargs)
        combos.append(w)
        return w

    fake_ttk = SimpleNamespace(
        Frame=_FakeWidget, Label=_FakeWidget, Radiobutton=_FakeWidget,
        Separator=_FakeWidget, Combobox=combobox,
        Style=lambda: _FakeWidget())
    canvas = MagicMock()
    monkeypatch.setattr(m, "ttk", fake_ttk)
    monkeypatch.setattr(m, "FigureCanvasTkAgg", lambda fig, parent: canvas)

    gui = _make_gui(tmp_path)
    gui.create_graph_frame(MagicMock())
    assert gui.ax_cp.get_ylabel() == "Capacitance, Cp (F)"
    assert gui.ax_g.get_ylabel() == "Conductance, G (S)"

    assert len(combos) == 2
    top, bottom = combos
    # Drop-down order (issue #53 J): R, X, Cp, G, D, then the rest.
    labels = [m.PLOT_COLUMN_LABELS[n] for n in m.PLOT_MENU_ORDER]
    for cb in combos:
        assert cb.kwargs["values"] == labels
        assert cb.kwargs["state"] == "readonly"  # never disabled
        assert cb.bindings["<<ComboboxSelected>>"] == gui._on_y_column_change
    assert top.get() == "Capacitance, Cp (F)"
    assert bottom.get() == "Conductance, G (S)"
    assert gui._y_combos[top] == (gui.top_y_var, "cp")
    assert gui._y_combos[bottom] == (gui.bottom_y_var, "g")

    # Selecting from the real handler path with an event.
    _feed(gui, _parallel_rc)
    gui.canvas = FigureCanvasAgg(gui.figure)
    gui.canvas.draw_idle = MagicMock()
    bottom.set("Reactance, X (Ω)")
    gui._on_y_column_change(SimpleNamespace(widget=bottom))
    assert gui.bottom_y_var.get() == "chi"
    assert gui.top_y_var.get() == "Cp"
    assert gui.ax_g.get_ylabel() == "Reactance, X (Ω)"
    assert list(gui.line_g.get_ydata()) == gui.data_storage["chi"]
    gui.canvas.draw_idle.assert_called()


def test_event_clears_only_changed_axis_decades(tmp_path):
    gui = _make_gui(tmp_path, scale="log")
    _feed(gui, _parallel_rc)
    top_cb, bottom_cb = _FakeWidget(), _FakeWidget()
    gui._y_combos = {top_cb: (gui.top_y_var, "cp"),
                     bottom_cb: (gui.bottom_y_var, "g")}
    wide = (1e-30, 1e30)
    gui._decade_ylims["g"] = wide  # expand-only: survives if not cleared
    gui._decade_ylims["cp"] = wide
    top_cb.set(m.PLOT_COLUMN_LABELS["lZl"])
    gui._on_y_column_change(SimpleNamespace(widget=top_cb))
    assert gui.top_y_var.get() == "lZl"
    assert gui._decade_ylims["g"] == wide         # untouched axis kept
    assert gui._decade_ylims["cp"] != wide        # changed axis re-snapped
    lo, hi = gui._decade_ylims["cp"]
    pos = gui.data_storage["lZl"]
    assert lo <= min(pos) and max(pos) <= hi and hi / lo <= 1e4


def test_start_sweep_keeps_choices_and_aliases(tmp_path, monkeypatch):
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc)
    _select(gui, "lZl", "theta(deg.)")
    gui._decade_ylims["cp"] = (1.0, 10.0)
    old_lists = {k: v for k, v in gui.data_storage.items()}

    gui.lcr_combobox = MagicMock(get=lambda: "GPIB0::17::INSTR")
    gui.entries = {k: MagicMock(get=lambda v=v: v) for k, v in {
        "sample_name": "S1", "ac_bias": "1", "dc_bias": "0",
        "delay": "0.1"}.items()}
    gui.aper_combobox = MagicMock(get=lambda: "MED")
    gui.cable_len_combobox = MagicMock(get=lambda: "1")
    gui.var_alc = MagicMock(get=lambda: False)
    gui.var_corr = MagicMock(get=lambda: False)
    gui.file_location_path = str(tmp_path)
    gui.sweep_frequencies = np.array(FREQS)
    gui.backend = MagicMock()
    gui.start_button = gui.stop_button = gui.scan_button = MagicMock()
    gui.stop_event = MagicMock()
    monkeypatch.setattr(m.threading, "Thread", MagicMock())
    monkeypatch.setattr(m.messagebox, "showerror", MagicMock())

    gui.start_sweep()
    m.messagebox.showerror.assert_not_called()
    assert gui.top_y_var.get() == "lZl"
    assert gui.bottom_y_var.get() == "theta(deg.)"
    assert gui._decade_ylims == {}
    for key, lst in gui.data_storage.items():
        assert lst == [] and lst is old_lists[key], key
    for alias, name in m.LEGACY_STORAGE_ALIASES.items():
        assert gui.data_storage[alias] is gui.data_storage[name]
    with open(gui.data_filepath, encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert lines[2].startswith("# Sweep: ")  # added with Advanced Options
    assert lines[3] == EXPECTED_HEADER

    # New sweep plots straight into the kept selection.
    _feed(gui, _parallel_rc, FREQS[:3])
    assert gui.ax_cp.get_ylabel() == EXPECTED_LABELS["lZl"]
    assert list(gui.line_g.get_ydata()) == gui.data_storage["theta(deg.)"]


# ---------------------------------------------------------------------------
# d. switching columns: every column, sign classes, empty data
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["auto", "log", "linear"])
@pytest.mark.parametrize("model", [_parallel_rc, _series_rlc])
def test_every_column_on_both_axes(tmp_path, mode, model):
    gui = _make_gui(tmp_path, scale=mode)
    _feed(gui, model)
    names = list(m.PLOT_COLUMN_NAMES)
    for top, bottom in zip(names, reversed(names)):
        _select(gui, top, bottom)
        for ax, line, name in ((gui.ax_cp, gui.line_cp, top),
                               (gui.ax_g, gui.line_g, bottom)):
            assert ax.get_ylabel() == EXPECTED_LABELS[name]
            assert list(line.get_ydata()) == gui.data_storage[name]
            assert list(line.get_xdata()) == FREQS
            vals = _finite(gui.data_storage[name])
            if mode == "linear" or not any(v > 0 for v in vals):
                assert ax.get_yscale() == "linear", name
            if ax.get_yscale() == "log" and mode == "auto":
                assert all(v > 0 for v in vals), name
            _ylim_covers(ax, gui.data_storage[name])
    gui.canvas.draw()  # last selection renders without error


def test_positive_wide_span_column_goes_log_in_auto(tmp_path):
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc)
    _select(gui, "lZl", "1/lZl")
    for ax, name in ((gui.ax_cp, "lZl"), (gui.ax_g, "1/lZl")):
        assert ax.get_yscale() == "log"
        lo, hi = ax.get_ylim()
        assert math.log10(lo) == int(math.log10(lo))  # decade-snapped
        assert math.log10(hi) == int(math.log10(hi))
        _ylim_covers(ax, gui.data_storage[name])
    # Narrow-span positive column (G is constant for Rp||C) -> linear.
    _select(gui, bottom="G(1/Rp)")
    assert gui.ax_g.get_yscale() == "linear"


@pytest.mark.parametrize("col", ["chi", "theta(deg.)", "theta"])
@pytest.mark.parametrize("mode", ["auto", "log"])
def test_negative_only_columns_fall_back_to_linear(tmp_path, col, mode):
    gui = _make_gui(tmp_path, scale=mode)
    _feed(gui, _parallel_rc)
    assert all(v < 0 for v in gui.data_storage[col])
    _select(gui, top="lZl", bottom=col)
    assert gui.ax_g.get_yscale() == "linear"
    assert "g" not in gui._decade_ylims
    _ylim_covers(gui.ax_g, gui.data_storage[col])
    assert gui.ax_cp.get_yscale() == "log"  # other axis unaffected


def test_mixed_sign_column(tmp_path):
    gui = _make_gui(tmp_path)
    _feed(gui, _series_rlc)
    chi = gui.data_storage["chi"]
    assert any(v < 0 for v in chi) and any(v > 0 for v in chi)
    _select(gui, bottom="chi")
    # auto: mixed sign spans many decades but must stay linear.
    assert gui.ax_g.get_yscale() == "linear"
    _ylim_covers(gui.ax_g, chi)
    # explicit log: honoured (positives exist), no exception.
    gui.y_scale_var.set("log")
    gui._on_y_scale_change()
    assert gui.ax_g.get_yscale() == "log"
    _ylim_covers(gui.ax_g, chi)
    gui.canvas.draw()


def test_switch_from_log_column_to_negative_and_back(tmp_path):
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc)
    _select(gui, top="lZl")
    assert gui.ax_cp.get_yscale() == "log"
    assert "cp" in gui._decade_ylims
    _select(gui, top="chi")
    assert gui.ax_cp.get_yscale() == "linear"
    assert "cp" not in gui._decade_ylims
    _ylim_covers(gui.ax_cp, gui.data_storage["chi"])
    _select(gui, top="lZl")
    assert gui.ax_cp.get_yscale() == "log"
    _ylim_covers(gui.ax_cp, gui.data_storage["lZl"])


def test_stale_decades_cleared_on_switch_via_var_only(tmp_path):
    """Changing the var without the handler (e.g. programmatically) still
    drops the old column's cached decades on the next refresh."""
    gui = _make_gui(tmp_path, scale="log")
    _feed(gui, _parallel_rc)
    _select(gui, top="lZl")
    old = gui._decade_ylims["cp"]
    gui.top_y_var.set("Cp")
    gui._update_sweep_plot()
    new = gui._decade_ylims["cp"]
    assert new != old
    assert new[1] / new[0] <= 100  # Cp is flat: not inherited |Z| span


@pytest.mark.parametrize("col", m.PLOT_COLUMN_NAMES)
def test_switch_with_no_data(tmp_path, col):
    gui = _make_gui(tmp_path)
    _select(gui, top=col, bottom=col)
    assert gui.ax_cp.get_ylabel() == EXPECTED_LABELS[col]
    assert gui.ax_g.get_ylabel() == EXPECTED_LABELS[col]
    assert len(gui.line_cp.get_ydata()) == 0
    assert gui._decade_ylims == {}
    gui.canvas.draw_idle.assert_called()
    gui.canvas.draw()


def test_unknown_selection_falls_back_to_defaults(tmp_path):
    gui = _make_gui(tmp_path)
    _feed(gui, _parallel_rc)
    _select(gui, top="nope", bottom="")
    assert gui.ax_cp.get_ylabel() == EXPECTED_LABELS["Cp"]
    assert gui.ax_g.get_ylabel() == EXPECTED_LABELS["G(1/Rp)"]


# ---------------------------------------------------------------------------
# e. switching mid-sweep never touches the file or acquired points
# ---------------------------------------------------------------------------

def test_switching_mid_sweep_keeps_file_and_points(tmp_path):
    freqs = list(np.geomspace(40, 2e6, 12))
    ref = _make_gui(tmp_path, name="ref.txt")
    _feed(ref, _series_rlc, freqs)

    gui = _make_gui(tmp_path)
    picks = [("chi", "B"), ("lZl", "theta"), ("Q", "Cs''"), ("Cp", "Rp")]
    for i, f in enumerate(freqs):
        r, x = _series_rlc(f)
        gui._process_sweep_point(f, r, x, 0)
        gui._update_sweep_plot()
        if i % 3 == 2:
            _select(gui, *picks[(i // 3) % len(picks)])
            assert len(gui.line_cp.get_ydata()) == i + 1

    with open(ref.data_filepath, encoding="utf-8") as a, \
            open(gui.data_filepath, encoding="utf-8") as b:
        assert a.read() == b.read()
    assert gui.data_storage == ref.data_storage
    assert len(gui.data_storage["freq"]) == len(freqs)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
