"""Top Y / Bottom Y pickers of the frequency-scan modules (issue #53 J).

Covers Frequency_Scan_E4980A_GUI and both Alpha-AN editions:

  * the chosen quantity stays readable in the picker. clam maps
    TCombobox foreground to white for {readonly focus}; on the white
    PlotY field that made the choice invisible while the picker had
    focus, i.e. right after picking from it. PlotY.TCombobox must map
    foreground itself.
  * drop-down order: R, X, Cp, G, D first, then every other saved
    column in its existing order, no duplicates, nothing missing. Only
    the list order changes; PLOT_COLUMNS (the saved-column mapping) is
    untouched.

The style and order checks need no Tk. The real-window check builds each
GUI in its own child interpreter (one Tk root per process, see
test_gui_windows_open_for_real.py) and only runs with
PICA_REAL_WINDOWS=1.
"""
import importlib.util
import json
import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# path -> GUI class
MODULES = {
    "pica/keysight/Frequency_Scan_E4980A_GUI.py": "LCR_Freq_GUI",
    "pica/novocontrol/Frequency_Scan_AlphaAN_GUI.py": "AlphaAN_FreqScan_GUI",
    "pica/novocontrol/Frequency_Scan_AlphaAN_32bit_GUI.py":
        "AlphaAN_FreqScan_GUI",
}
FIRST = ["R(Rs)", "chi", "Cp", "G(1/Rp)", "D"]


def _load(rel):
    name = "yaxis_visible_" + os.path.basename(rel)[:-3]
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(REPO_ROOT, rel))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LOADED = {rel: _load(rel) for rel in MODULES}


def _saved_columns(mod):
    """Saved non-frequency columns in their existing (file) order."""
    names = getattr(mod, "PLOT_COLUMN_NAMES", None)
    return list(names if names is not None else mod.PLOT_COLUMNS)


@pytest.mark.parametrize("rel", list(MODULES))
def test_menu_order_first_five_then_rest(rel):
    mod = LOADED[rel]
    saved = _saved_columns(mod)
    order = list(mod.PLOT_MENU_ORDER)
    assert all(name in saved for name in FIRST)
    assert order[:5] == FIRST
    assert order[5:] == [n for n in saved if n not in FIRST]
    assert sorted(order) == sorted(saved)        # nothing lost or added
    assert len(set(order)) == len(order)         # no duplicates


@pytest.mark.parametrize("rel", list(MODULES))
def test_first_five_are_r_x_cp_g_d(rel):
    labels = LOADED[rel].PLOT_COLUMN_LABELS
    shown = [labels[n] for n in FIRST]
    assert shown == [
        "Series Resistance, Rs (Ω)",
        "Reactance, X (Ω)",
        "Capacitance, Cp (F)",
        "Conductance, G (S)",
        "Dissipation Factor, D",
    ]


@pytest.mark.parametrize("rel", list(MODULES))
def test_saved_column_mapping_unchanged(rel):
    """The reorder is display-only: the file/storage order is as before."""
    mod = LOADED[rel]
    if hasattr(mod, "PLOT_COLUMN_NAMES"):  # E4980A
        assert list(mod.PLOT_COLUMN_NAMES) == \
            mod.LCR_Freq_GUI.DATA_HEADER.split("\t")[1:]
        assert [i for _, i, _ in mod.PLOT_COLUMNS] == list(range(18))
    else:
        # WinDETA header names are space-padded in the file.
        assert list(mod.PLOT_COLUMNS) == [
            h.strip() for h in (mod.WINDETA_HEADER.split("\t")[1:]
                                + mod.PICA_HEADER.split("\t")[1:])]


class _StyleRecorder:
    maps = {}
    configs = {}

    def __init__(self, *a, **k):
        pass

    def theme_use(self, *a):
        pass

    def configure(self, name, **kw):
        type(self).configs.setdefault(name, {}).update(kw)

    def map(self, name, **kw):
        type(self).maps.setdefault(name, {}).update(kw)

    def layout(self, *a, **k):
        return []

    def lookup(self, *a, **k):
        return ""

    def element_create(self, *a, **k):
        pass


@pytest.mark.parametrize("rel", list(MODULES))
def test_plot_y_style_maps_foreground_for_focused_readonly(rel, monkeypatch):
    mod = LOADED[rel]
    gui_cls = getattr(mod, MODULES[rel])
    _StyleRecorder.maps, _StyleRecorder.configs = {}, {}
    monkeypatch.setattr(mod.ttk, "Style", _StyleRecorder)
    gui = object.__new__(gui_cls)
    gui.root = MagicMock()
    gui.setup_styles()
    plot_y = _StyleRecorder.maps["PlotY.TCombobox"]
    dark = gui_cls.CLR_TEXT_DARK
    # ("readonly", dark) also matches {readonly focus}, overriding the
    # clam TCombobox map that turns the text white.
    assert ("readonly", dark) in [tuple(s) for s in plot_y["foreground"]]
    assert ("readonly", "#FFFFFF") in \
        [tuple(s) for s in plot_y["fieldbackground"]]


# ---------------------------------------------------------------------------
# Real Tk, one child interpreter per module (PICA_REAL_WINDOWS=1 only)
# ---------------------------------------------------------------------------

_CHILD = r'''
import importlib.util, json, os, sys
from unittest.mock import MagicMock
rel, cls_name, repo = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, repo)
spec = importlib.util.spec_from_file_location("m", os.path.join(repo, rel))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
# No instrument: the backend is a mock and nothing is registered atexit.
for name in ("LCR_Backend", "AlphaAN_Backend"):
    if hasattr(m, name):
        setattr(m, name, MagicMock())
m.atexit.register = lambda *a, **k: None
import tkinter as tk
from tkinter import ttk
out = {}
root = tk.Tk()
root.withdraw()
errors = []
root.report_callback_exception = lambda *e: errors.append(repr(e[1]))
gui = getattr(m, cls_name)(root)
root.update()
if hasattr(gui, "_y_combos"):            # E4980A
    combos = list(gui._y_combos)
    axes = (gui.ax_cp, gui.ax_g)
else:                                    # Alpha-AN
    combos = [gui.top_y_combobox, gui.bottom_y_combobox]
    axes = (gui.ax_eps1, gui.ax_tand)
out["before"] = [c.get() for c in combos]
out["values"] = [list(c.cget("values")) for c in combos]
out["ylabels_before"] = [ax.get_ylabel() for ax in axes]
style = ttk.Style(root)
out["fg_focus"] = str(style.lookup("PlotY.TCombobox", "foreground",
                                   ["readonly", "focus"]))
out["fg_plain"] = str(style.lookup("PlotY.TCombobox", "foreground",
                                   ["readonly"]))
out["field_focus"] = str(style.lookup("PlotY.TCombobox", "fieldbackground",
                                      ["readonly", "focus"]))
# Pick the first list entry on the top picker the way a click would end:
# value set, <<ComboboxSelected>> fired, picker keeps focus.
top = combos[0]
top.focus_force()
top.set(top.cget("values")[0])
top.event_generate("<<ComboboxSelected>>")
root.update()
out["after"] = top.get()
out["state_after"] = list(top.state())
out["ylabel_after"] = axes[0].get_ylabel()
out["empty_after"] = len(axes[0].lines[0].get_xdata()) == 0
out["errors"] = errors
root.destroy()
sys.stdout.write("RESULT " + json.dumps(out) + "\n")
sys.stdout.flush()
os._exit(0)
'''


@pytest.mark.real_windows
@pytest.mark.parametrize("rel", list(MODULES))
def test_real_window_picker_shows_choice_before_any_data(rel):
    mod = LOADED[rel]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, rel, MODULES[rel], REPO_ROOT],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
        env=env, cwd=REPO_ROOT)
    lines = [ln for ln in proc.stdout.splitlines()
             if ln.startswith("RESULT ")]
    assert lines, proc.stdout + proc.stderr
    r = json.loads(lines[-1][len("RESULT "):])
    labels = mod.PLOT_COLUMN_LABELS
    menu = [labels[n] for n in mod.PLOT_MENU_ORDER]
    defaults = [labels[mod.DEFAULT_TOP_Y], labels[mod.DEFAULT_BOTTOM_Y]]
    gui_cls = getattr(mod, MODULES[rel])
    # The window has just opened, no data: both pickers already show
    # their default quantity and the axes carry the matching label.
    assert r["before"] == defaults
    assert r["ylabels_before"] == defaults
    assert r["values"] == [menu, menu]
    # Readable whether or not the picker has focus.
    assert r["fg_focus"].lower() == gui_cls.CLR_TEXT_DARK.lower()
    assert r["fg_plain"].lower() == gui_cls.CLR_TEXT_DARK.lower()
    assert r["fg_focus"].lower() != r["field_focus"].lower()
    # Picking with no data: picker shows it, axis label follows, plot
    # stays empty, no Tk callback error.
    assert r["after"] == labels["R(Rs)"]
    assert r["ylabel_after"] == labels["R(Rs)"]
    assert r["empty_after"]
    assert r["errors"] == []
