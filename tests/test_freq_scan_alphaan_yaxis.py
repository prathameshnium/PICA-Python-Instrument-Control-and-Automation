"""
Selectable live Y-axis columns of the Alpha-AN Frequency Scan, in BOTH
editions (64-bit VISA and 32-bit NI-488.2).

Every saved non-frequency column (10 WinDETA + 18 PICA .dat) can be shown
on the top or the bottom plot, switched live mid-sweep, without changing a
byte of what is saved.

No instrument, no Tk window: the GUI methods run on bare objects with a
real headless matplotlib Figure + FigureCanvasAgg (never pyplot), the same
pattern as tests/test_plot_refresh.py. Runs under pytest or as plain python.
"""
import ast
import importlib.util
import math
import os
import tempfile
from unittest.mock import MagicMock, patch

import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import AutoLocator, FixedLocator, LogLocator

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOVO_DIR = os.path.join(REPO_ROOT, "pica", "novocontrol")
EDITIONS = {
    "64-bit": os.path.join(NOVO_DIR, "Frequency_Scan_AlphaAN_GUI.py"),
    "32-bit": os.path.join(NOVO_DIR, "Frequency_Scan_AlphaAN_32bit_GUI.py"),
}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODULES = {bits: _load(f"alphaan_yaxis_{bits[:2]}", path)
           for bits, path in EDITIONS.items()}
EDITION_IDS = list(MODULES)

FREQS = (20.0, 100.0, 1e3, 1e4, 1e5, 1e6)
NEGATIVE_COLUMNS = ("chi", "Phi [Deg]", "theta(deg.)")
POSITIVE_COLUMNS = ("Eps'", "Sig' [S/cm]")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

class _Var:
    """Stand-in for tk.StringVar / tk.BooleanVar."""

    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _Widget:
    """Records every config() call."""

    def __init__(self):
        self.calls = []

    def config(self, **kw):
        self.calls.append(kw)

    configure = config


def _rc_point(mod, f, c0, rp=2e5, cp=33e-12):
    """One parallel R||C sample point -> (row, extra, derived)."""
    w = 2 * math.pi * f
    z = 1 / (1 / rp + 1j * w * cp)
    R, X = z.real, z.imag
    return (mod.impedance_to_dielectric(R, X, f, c0),
            mod.loss_phase_cp_g(R, X, f),
            mod.derived_columns(f, R, X))


def _points(mod):
    c0 = mod.compute_c0_from_area(100.0, 1.0)
    return [_rc_point(mod, f, c0) for f in FREQS]


def _gui(mod, top=None, bottom=None, log_y=True):
    """Bare AlphaAN_FreqScan_GUI with a real Agg figure laid out like
    create_graph_frame (empty axes: log x, xlim 10..1e7, no y ticks)."""
    gui = object.__new__(mod.AlphaAN_FreqScan_GUI)
    gui.data_storage = mod.new_data_storage()
    gui.log = lambda msg: None
    gui.txt_filepath = ""
    gui.dat_filepath = ""
    fig = Figure()
    gui.figure = fig
    gui.ax_eps1 = fig.add_subplot(2, 1, 1)
    gui.line_eps1, = gui.ax_eps1.plot([], [])
    gui.ax_tand = fig.add_subplot(2, 1, 2)
    gui.line_tand, = gui.ax_tand.plot([], [])
    for ax in (gui.ax_eps1, gui.ax_tand):
        ax.set_xscale("log")
        ax.set_xlim(10, 1e7)
        ax.set_yticks([])
    gui.canvas = FigureCanvasAgg(fig)
    gui.progress_bar = {}
    gui.sweep_index = 0
    gui._decade_ylims = {}
    gui.log_y_var = _Var(log_y)
    labels = mod.PLOT_COLUMN_LABELS
    gui.top_y_var = _Var(labels[top or mod.DEFAULT_TOP_Y])
    gui.bottom_y_var = _Var(labels[bottom or mod.DEFAULT_BOTTOM_Y])
    return gui


def _feed(mod, gui, points=None):
    for row, extra, derived in points or _points(mod):
        gui._process_sweep_point(row, extra, derived, 1)
    gui._update_sweep_plot()


def _select(mod, gui, which, column):
    getattr(gui, which + "_y_var").set(mod.PLOT_COLUMN_LABELS[column])
    gui._on_y_column_change()


def _render(gui):
    gui.canvas.draw()  # a real Agg render: must not raise


def _method_source(path, method):
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name == method:
            return ast.get_source_segment(src, node)
    raise AssertionError(f"{method} not found in {path}")


# ---------------------------------------------------------------------------
# a. parity between the editions
# ---------------------------------------------------------------------------

def test_editions_share_columns_labels_and_defaults():
    m64, m32 = MODULES["64-bit"], MODULES["32-bit"]
    assert m64.PLOT_COLUMNS == m32.PLOT_COLUMNS
    assert m64.PLOT_COLUMN_LABELS == m32.PLOT_COLUMN_LABELS
    assert m64.WINDETA_PLOT_COLUMNS == m32.WINDETA_PLOT_COLUMNS
    assert m64.PICA_PLOT_COLUMNS == m32.PICA_PLOT_COLUMNS
    assert m64.DEFAULT_TOP_Y == m32.DEFAULT_TOP_Y == "Eps'"
    assert m64.DEFAULT_BOTTOM_Y == m32.DEFAULT_BOTTOM_Y == "Tan(Delta)"
    assert m64.LEGACY_PLOT_KEYS == m32.LEGACY_PLOT_KEYS


def test_editions_share_the_y_axis_methods_verbatim():
    for method in ("_on_y_column_change", "_y_column", "_plot_storage",
                   "_process_sweep_point", "_update_sweep_plot",
                   "_decade_autoscale_y", "create_graph_frame",
                   "_set_inputs_enabled"):
        assert (_method_source(EDITIONS["64-bit"], method)
                == _method_source(EDITIONS["32-bit"], method)), method


def test_transport_invariants_kept():
    with open(EDITIONS["32-bit"], encoding="utf-8") as fh:
        assert "import pyvisa" not in fh.read()
    with open(EDITIONS["64-bit"], encoding="utf-8") as fh:
        assert "import ctypes" not in fh.read()


# ---------------------------------------------------------------------------
# b. the columns are exactly the saved headers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bits", EDITION_IDS)
def test_columns_match_both_file_headers_in_order(bits):
    mod = MODULES[bits]
    windeta = [c.strip() for c in mod.WINDETA_HEADER.split("\t")[1:]]
    pica = [c.strip() for c in mod.PICA_HEADER.split("\t")[1:]]
    assert len(windeta) == 10 and len(pica) == 18
    assert [n for n, _ in mod.WINDETA_PLOT_COLUMNS] == windeta
    assert [n for n, _ in mod.PICA_PLOT_COLUMNS] == pica
    assert list(mod.PLOT_COLUMNS) == windeta + pica
    assert len(mod.PLOT_COLUMNS) == 28


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_labels_are_unique_and_named_as_specified(bits):
    mod = MODULES[bits]
    labels = list(mod.PLOT_COLUMN_LABELS.values())
    assert len(set(labels)) == len(labels) == 28
    assert mod.PLOT_COLUMN_LABELS["Eps'"] == "Permittivity, ε′"
    assert mod.PLOT_COLUMN_LABELS["Tan(Delta)"] == "Loss factor, tan δ"
    assert mod.PLOT_COLUMN_LABELS["chi"] == "Reactance, X (Ω)"
    assert mod.PLOT_COLUMN_LABELS["Cs''"] == (
        "Series Imaginary Capacitance, Cs'' (F)")


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_plot_column_of_accepts_label_or_name(bits):
    mod = MODULES[bits]
    for name, label in mod.PLOT_COLUMN_LABELS.items():
        assert mod.plot_column_of(label, "x") == name
        assert mod.plot_column_of(name, "x") == name
    assert mod.plot_column_of("", "Eps'") == "Eps'"
    assert mod.plot_column_of("nonsense", "Tan(Delta)") == "Tan(Delta)"


# ---------------------------------------------------------------------------
# c. storage of all 28 columns, aliases, unchanged files
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bits", EDITION_IDS)
def test_new_data_storage_aliases_legacy_keys(bits):
    mod = MODULES[bits]
    store = mod.new_data_storage()
    assert set(store) == {"freq", "eps1", "tand", *mod.PLOT_COLUMNS}
    assert store["eps1"] is store["Eps'"]
    assert store["tand"] is store["Tan(Delta)"]


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_process_point_stores_every_column_from_file_rows(bits):
    mod = MODULES[bits]
    gui = _gui(mod)
    points = _points(mod)
    for row, extra, derived in points:
        gui._process_sweep_point(row, extra, derived, 1)
    store = gui.data_storage
    assert store["freq"] == [row[0] for row, _, _ in points]
    for i, (row, extra, derived) in enumerate(points):
        windeta, pica = mod.file_rows(row, extra, derived)
        values = list(windeta[1:]) + list(pica[1:])
        for name, value in zip(mod.PLOT_COLUMNS, values):
            assert store[name][i] == value, (name, i)
    # legacy keys stay the same objects, with eps' and tan delta
    assert store["eps1"] is store["Eps'"]
    assert store["tand"] is store["Tan(Delta)"]
    assert store["eps1"] == [row[1] for row, _, _ in points]
    assert store["tand"] == [extra[0] for _, extra, _ in points]
    assert all(len(store[n]) == len(points) for n in mod.PLOT_COLUMNS)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_start_sweep_style_clear_keeps_aliases(bits):
    # start_sweep clears every list in place; the aliases must survive.
    mod = MODULES[bits]
    gui = _gui(mod)
    _feed(mod, gui)
    for key in gui.data_storage:
        gui.data_storage[key].clear()
    assert all(not v for v in gui.data_storage.values())
    assert gui.data_storage["eps1"] is gui.data_storage["Eps'"]
    _feed(mod, gui)
    assert gui.data_storage["eps1"] == gui.data_storage["Eps'"]
    assert len(gui.data_storage["tand"]) == len(FREQS)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_legacy_only_store_is_upgraded_with_shared_aliases(bits):
    # Older callers build {"freq", "eps1", "tand"} by hand.
    mod = MODULES[bits]
    gui = _gui(mod)
    gui.data_storage = {"freq": [], "eps1": [], "tand": []}
    eps1, tand = gui.data_storage["eps1"], gui.data_storage["tand"]
    _feed(mod, gui)
    assert gui.data_storage["Eps'"] is eps1
    assert gui.data_storage["Tan(Delta)"] is tand
    assert len(eps1) == len(tand) == len(FREQS)
    assert len(gui.data_storage["chi"]) == len(FREQS)


def _sweep_files(mod, top, bottom, out_dir, save_txt=True, save_dat=True):
    gui = _gui(mod, top=top, bottom=bottom)
    gui.txt_filepath = os.path.join(out_dir, "a.txt") if save_txt else ""
    gui.dat_filepath = os.path.join(out_dir, "a.dat") if save_dat else ""
    for path in (gui.txt_filepath, gui.dat_filepath):
        if path:
            open(path, "wb").close()
    _feed(mod, gui)
    out = []
    for path in (gui.txt_filepath, gui.dat_filepath):
        if path:
            with open(path, "rb") as fh:
                out.append(fh.read())
        else:
            out.append(None)
    return out, gui


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_saved_files_are_byte_identical_whatever_is_plotted(bits):
    mod = MODULES[bits]
    want_txt, want_dat = b"", b""
    for row, extra, derived in _points(mod):
        windeta, pica = mod.file_rows(row, extra, derived)
        want_txt += ("\t".join(f"{v:.5e}" for v in windeta)
                     + "\r\n").encode("utf-8")
        want_dat += ("\t".join(f"{v:.5e}" for v in pica)
                     + "\r\n").encode("utf-8")
    for top, bottom in ((None, None), ("chi", "Cs''"),
                        ("Phi [Deg]", "Sig' [S/cm]"), ("Omega", "Eps'")):
        with tempfile.TemporaryDirectory() as tmp:
            (txt, dat), _ = _sweep_files(mod, top, bottom, tmp)
        assert txt == want_txt, (top, bottom)
        assert dat == want_dat, (top, bottom)
        assert txt.count(b"\t") == len(FREQS) * 10
        assert dat.count(b"\t") == len(FREQS) * 18


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_all_columns_available_when_only_one_format_is_saved(bits):
    mod = MODULES[bits]
    for save_txt, save_dat in ((True, False), (False, True), (False, False)):
        with tempfile.TemporaryDirectory() as tmp:
            (txt, dat), gui = _sweep_files(
                mod, "Rp", "Modulus''", tmp, save_txt, save_dat)
            assert sorted(os.listdir(tmp)) == sorted(
                n for n, on in (("a.txt", save_txt), ("a.dat", save_dat))
                if on)
        assert (txt is None) != save_txt and (dat is None) != save_dat
        for name in mod.PLOT_COLUMNS:
            assert len(gui.data_storage[name]) == len(FREQS), name
        assert list(gui.line_eps1.get_ydata()) == gui.data_storage["Rp"]


# ---------------------------------------------------------------------------
# d. switching columns: data, labels, scaling, empty axes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bits", EDITION_IDS)
def test_defaults_plot_eps_prime_and_tan_delta(bits):
    mod = MODULES[bits]
    gui = _gui(mod)
    _feed(mod, gui)
    assert gui.ax_eps1.get_ylabel() == "Permittivity, ε′"
    assert gui.ax_tand.get_ylabel() == "Loss factor, tan δ"
    assert list(gui.line_eps1.get_xdata()) == gui.data_storage["freq"]
    assert list(gui.line_eps1.get_ydata()) == gui.data_storage["Eps'"]
    assert list(gui.line_tand.get_ydata()) == gui.data_storage["Tan(Delta)"]
    assert gui.ax_eps1.get_yscale() == "log"
    assert isinstance(gui.ax_eps1.yaxis.get_major_locator(), LogLocator)
    _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_every_column_can_be_shown_on_both_plots(bits):
    mod = MODULES[bits]
    for log_y in (True, False):
        gui = _gui(mod, log_y=log_y)
        _feed(mod, gui)
        for name in mod.PLOT_COLUMNS:
            _select(mod, gui, "top", name)
            _select(mod, gui, "bottom", name)
            want = gui.data_storage[name]
            assert list(gui.line_eps1.get_ydata()) == want, name
            assert list(gui.line_tand.get_ydata()) == want, name
            label = mod.PLOT_COLUMN_LABELS[name]
            assert gui.ax_eps1.get_ylabel() == label
            assert gui.ax_tand.get_ylabel() == label
            lo, hi = gui.ax_eps1.get_ylim()
            finite = [v for v in want if math.isfinite(v)]
            assert lo <= min(finite) and max(finite) <= hi, (name, log_y)
            _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_column_change_clears_decade_limits_and_redraws(bits):
    mod = MODULES[bits]
    gui = _gui(mod)
    _feed(mod, gui)
    assert gui._decade_ylims
    gui._decade_ylims[("top", "stale")] = (1e-9, 1e9)
    calls = []
    original = gui._update_sweep_plot
    gui._update_sweep_plot = lambda: (calls.append(1), original())
    gui.top_y_var.set(mod.PLOT_COLUMN_LABELS["Sig' [S/cm]"])
    gui._on_y_column_change()
    assert calls == [1]
    assert ("top", "stale") not in gui._decade_ylims
    assert list(gui.line_eps1.get_ydata()) == gui.data_storage["Sig' [S/cm]"]


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_log_to_linear_for_negative_columns_and_back(bits):
    mod = MODULES[bits]
    gui = _gui(mod)  # log-Y on
    _feed(mod, gui)
    assert gui.ax_eps1.get_yscale() == "log"
    for neg in NEGATIVE_COLUMNS:
        assert max(gui.data_storage[neg]) < 0, neg
        for pos in POSITIVE_COLUMNS:
            _select(mod, gui, "top", pos)
            assert gui.ax_eps1.get_yscale() == "log", pos
            assert isinstance(gui.ax_eps1.yaxis.get_major_locator(),
                              LogLocator)
            lo, hi = gui.ax_eps1.get_ylim()
            vals = gui.data_storage[pos]
            assert lo <= min(vals) and max(vals) <= hi
            # whole decades
            assert math.log10(lo) == round(math.log10(lo))
            assert math.log10(hi) == round(math.log10(hi))
            _render(gui)

            _select(mod, gui, "top", neg)
            assert gui.ax_eps1.get_yscale() == "linear", neg
            assert isinstance(gui.ax_eps1.yaxis.get_major_locator(),
                              AutoLocator)
            lo, hi = gui.ax_eps1.get_ylim()
            vals = gui.data_storage[neg]
            assert lo <= min(vals) and max(vals) <= hi, neg
            assert ("top", neg) not in gui._decade_ylims
            _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_mixed_sign_column_falls_back_to_linear(bits):
    # Capacitive points then inductive ones: tan delta, Phi, chi change sign.
    mod = MODULES[bits]
    c0 = mod.compute_c0_from_area(100.0, 1.0)
    points = _points(mod)
    for f in (3e6, 5e6):
        R, X = 27.2, 6.5  # series R-L at the top of the band
        points.append((mod.impedance_to_dielectric(R, X, f, c0),
                       mod.loss_phase_cp_g(R, X, f),
                       mod.derived_columns(f, R, X)))
    gui = _gui(mod, top="Phi [Deg]", bottom="Tan(Delta)")
    _feed(mod, gui, points)
    for ax, name in ((gui.ax_eps1, "Phi [Deg]"),
                     (gui.ax_tand, "Tan(Delta)")):
        vals = gui.data_storage[name]
        assert min(vals) < 0 < max(vals), name
        assert ax.get_yscale() == "linear"
        lo, hi = ax.get_ylim()
        assert lo <= min(vals) and max(vals) <= hi
    _render(gui)
    _select(mod, gui, "top", "lZl")  # |Z| is positive -> log again
    assert gui.ax_eps1.get_yscale() == "log"
    _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_stale_cached_limits_still_restore_log_scale(bits):
    # The variable changed without the combobox event (no clear): the
    # cached decade limits match, yet the axis must still go back to log.
    mod = MODULES[bits]
    gui = _gui(mod)
    _feed(mod, gui)
    gui.top_y_var.set(mod.PLOT_COLUMN_LABELS["chi"])
    gui._update_sweep_plot()
    assert gui.ax_eps1.get_yscale() == "linear"
    gui.top_y_var.set(mod.PLOT_COLUMN_LABELS["Eps'"])
    gui._update_sweep_plot()
    assert gui.ax_eps1.get_yscale() == "log"


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_linear_mode_switching(bits):
    mod = MODULES[bits]
    gui = _gui(mod, log_y=False)
    _feed(mod, gui)
    for name in ("Eps'", "chi", "Sig' [S/cm]", "theta(deg.)"):
        _select(mod, gui, "bottom", name)
        assert gui.ax_tand.get_yscale() == "linear"
        assert isinstance(gui.ax_tand.yaxis.get_major_locator(),
                          AutoLocator)
        lo, hi = gui.ax_tand.get_ylim()
        vals = gui.data_storage[name]
        assert lo <= min(vals) and max(vals) <= hi, name
        _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_log_toggle_round_trip_after_column_switch(bits):
    mod = MODULES[bits]
    gui = _gui(mod, top="Sig' [S/cm]")
    _feed(mod, gui)
    assert gui.ax_eps1.get_yscale() == "log"
    gui.log_y_var.set(False)
    gui._on_log_y_toggle()
    assert gui.ax_eps1.get_yscale() == "linear"
    gui.log_y_var.set(True)
    gui._on_log_y_toggle()
    assert gui.ax_eps1.get_yscale() == "log"
    _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_switching_before_any_point_keeps_empty_axes(bits):
    mod = MODULES[bits]
    for log_y in (True, False):
        gui = _gui(mod, log_y=log_y)
        draws = []
        gui.canvas.draw_idle = lambda: draws.append(1)
        _select(mod, gui, "top", "chi")
        _select(mod, gui, "bottom", "Cp")
        assert draws == [1, 1]
        assert gui.ax_eps1.get_ylabel() == "Reactance, X (Ω)"
        assert gui.ax_tand.get_ylabel() == "Capacitance, Cp (F)"
        for ax in (gui.ax_eps1, gui.ax_tand):
            assert list(ax.get_yticks()) == []
            assert ax.get_yscale() == "linear"
            assert ax.get_xlim() == (10, 1e7)
        assert list(gui.line_eps1.get_ydata()) == []
        _render(gui)
        # first points arrive: real ticks appear (no leftover empty locator)
        _feed(mod, gui)
        for ax in (gui.ax_eps1, gui.ax_tand):
            loc = ax.yaxis.get_major_locator()
            assert not isinstance(loc, FixedLocator)
            assert len(ax.get_yticks()) > 0
        assert gui.ax_eps1.get_yscale() == "linear"  # chi is negative
        assert gui.ax_tand.get_yscale() == ("log" if log_y else "linear")
        _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_log_axis_keeps_log_ticks_point_after_point(bits):
    # The old code put an AutoLocator on the log axis on every point.
    mod = MODULES[bits]
    gui = _gui(mod)
    for row, extra, derived in _points(mod) * 3:
        gui._process_sweep_point(row, extra, derived, 1)
        gui._update_sweep_plot()
        assert isinstance(gui.ax_eps1.yaxis.get_major_locator(), LogLocator)
    _render(gui)


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_selection_survives_a_new_sweep(bits):
    # start_sweep only clears the data; the chosen columns stay.
    mod = MODULES[bits]
    src = _method_source(EDITIONS[bits], "start_sweep")
    for name in ("top_y_var", "bottom_y_var", "top_y_combobox",
                 "bottom_y_combobox"):
        assert name not in src, name
    gui = _gui(mod, top="Q", bottom="Ls")
    _feed(mod, gui)
    for key in gui.data_storage:
        gui.data_storage[key].clear()
    gui._decade_ylims.clear()
    _feed(mod, gui)
    assert gui.ax_eps1.get_ylabel() == mod.PLOT_COLUMN_LABELS["Q"]
    assert gui.ax_tand.get_ylabel() == mod.PLOT_COLUMN_LABELS["Ls"]
    assert list(gui.line_tand.get_ydata()) == gui.data_storage["Ls"]


# ---------------------------------------------------------------------------
# e. the pickers stay live during a run; the plot bar is built right
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bits", EDITION_IDS)
def test_set_inputs_enabled_never_touches_the_pickers(bits):
    mod = MODULES[bits]
    gui = object.__new__(mod.AlphaAN_FreqScan_GUI)
    gui.entries = {"a": _Widget(), "b": _Widget()}
    gui.geom_radios = [_Widget(), _Widget()]
    gui.freq_combobox = _Widget()
    gui.wire_combobox = _Widget()
    gui.visa_combobox = _Widget()
    gui.custom_freq_text = _Widget()
    gui.log_freq_entries = {"start": _Widget()}
    gui.top_y_combobox = _Widget()
    gui.bottom_y_combobox = _Widget()
    gui._set_inputs_enabled(False)
    assert gui.freq_combobox.calls == [{"state": "disabled"}]
    assert gui.top_y_combobox.calls == []
    assert gui.bottom_y_combobox.calls == []
    src = _method_source(EDITIONS[bits], "_set_inputs_enabled")
    assert "top_y" not in src and "bottom_y" not in src


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_create_graph_frame_builds_the_plot_bar(bits):
    # Run the real create_graph_frame with ttk and the Tk canvas mocked:
    # the Figure is real, the widgets are recorded.
    mod = MODULES[bits]
    gui = object.__new__(mod.AlphaAN_FreqScan_GUI)
    gui.log_y_var = _Var(True)
    gui.top_y_var = _Var(mod.PLOT_COLUMN_LABELS[mod.DEFAULT_TOP_Y])
    gui.bottom_y_var = _Var(mod.PLOT_COLUMN_LABELS[mod.DEFAULT_BOTTOM_Y])
    parent = object()
    fake_ttk = MagicMock()
    combos = [MagicMock(name="top"), MagicMock(name="bottom")]
    fake_ttk.Combobox.side_effect = combos
    with patch.object(mod, "ttk", fake_ttk), \
            patch.object(mod, "FigureCanvasTkAgg", MagicMock()):
        gui.create_graph_frame(parent)

    plot_bar = fake_ttk.Frame.return_value
    fake_ttk.Frame.assert_called_once_with(parent, style="PlotBar.TFrame")
    check_args, check_kw = fake_ttk.Checkbutton.call_args
    assert check_args == (plot_bar,)
    assert check_kw["text"] == "Log Y scale (decade autoscale)"
    assert check_kw["variable"] is gui.log_y_var
    assert check_kw["style"] == "PlotBar.TCheckbutton"
    label_texts = [c.kwargs["text"] for c in fake_ttk.Label.call_args_list]
    assert label_texts == ["Top Y:", "Bottom Y:"]
    assert all(c.kwargs["style"] == "PlotBar.TLabel"
               for c in fake_ttk.Label.call_args_list)

    # Drop-down order (issue #53 J): R, X, Cp, G, D, then the rest.
    labels = [mod.PLOT_COLUMN_LABELS[n] for n in mod.PLOT_MENU_ORDER]
    assert gui.top_y_combobox is combos[0]
    assert gui.bottom_y_combobox is combos[1]
    for call, var, combo in zip(fake_ttk.Combobox.call_args_list,
                                (gui.top_y_var, gui.bottom_y_var), combos):
        assert call.args == (plot_bar,)
        assert call.kwargs["state"] == "readonly"
        assert call.kwargs["textvariable"] is var
        assert list(call.kwargs["values"]) == labels
        combo.bind.assert_called_once_with("<<ComboboxSelected>>",
                                           gui._on_y_column_change)
    # default labels and empty axes
    assert gui.ax_eps1.get_ylabel() == "Permittivity, ε′"
    assert gui.ax_tand.get_ylabel() == "Loss factor, tan δ"
    assert list(gui.ax_eps1.get_yticks()) == []


@pytest.mark.parametrize("bits", EDITION_IDS)
def test_column_change_event_clears_the_combobox_highlight(bits):
    mod = MODULES[bits]
    gui = _gui(mod)
    _feed(mod, gui)
    widget = MagicMock()
    gui.top_y_var.set(mod.PLOT_COLUMN_LABELS["D"])
    gui._on_y_column_change(MagicMock(widget=widget))
    widget.selection_clear.assert_called_once_with()
    assert list(gui.line_eps1.get_ydata()) == gui.data_storage["D"]


if __name__ == "__main__":
    import inspect
    failed = 0
    for test_name, func in sorted(globals().items()):
        if not (test_name.startswith("test_") and callable(func)):
            continue
        arg_sets = ([()] if not inspect.signature(func).parameters
                    else [(b,) for b in EDITION_IDS])
        for args in arg_sets:
            try:
                func(*args)
                print("PASS", test_name, *args)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print("FAIL", test_name, *args, repr(exc))
    raise SystemExit(1 if failed else 0)
