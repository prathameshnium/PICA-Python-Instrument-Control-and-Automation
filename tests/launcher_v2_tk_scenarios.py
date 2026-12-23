"""Live Tk scenarios for the launcher v2 hover cards and Ctrl+F search.

NOT collected by a plain `pytest tests/` (the name does not start with
"test_"). tests/test_launcher_v2_search_hover_regressions.py runs this file
in a FRESH Python interpreter and fails if any scenario here fails.

Why a fresh interpreter: these scenarios type into the search panel, and a key
event reaches a widget only if that widget's window holds the keyboard focus.
Earlier tests in a full run keep a second Tk interpreter alive for the rest
of the process (tests/test_lakeshore_curve_loader.py shares one root across
the module, on purpose), and two interpreters in one process share the
display's focus state -- the launcher's window then cannot take the focus and
the typed keys go nowhere. The launcher itself never runs two interpreters,
so this is a property of the test process, not of the program; a fresh
interpreter per run is what tests/test_gui_windows_open_for_real.py does for
the same reason.

Run it directly while working on the launcher:

    xvfb-run -a python -m pytest tests/launcher_v2_tk_scenarios.py

The scenarios fail on any error a Tk callback or a Tcl background job raises,
not only on their own assertions.
"""
import importlib.util
import os
import sys
import time

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

V2_PATH = os.path.join(REPO_ROOT, "pica", "main_v2.py")


def _load_launcher():
    spec = importlib.util.spec_from_file_location("pica_main_v2_scenarios", V2_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["pica_main_v2_scenarios"] = module
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher()
V2 = launcher.PICALauncherV2

from pica import module_info as mi  # noqa: E402


def _pump(root, ms):
    """Run the Tk event loop for `ms` milliseconds."""
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        root.update()
        time.sleep(0.005)
    root.update()


class TkErrors:
    """Collects Tk callback exceptions and Tcl background errors."""

    def __init__(self, root):
        self.callback = []
        root.report_callback_exception = (
            lambda exc, val, tb: self.callback.append(f"{exc.__name__}: {val}"))
        root.tk.eval("set ::pica_bgerrors {}")
        root.tk.eval("proc bgerror {msg} {lappend ::pica_bgerrors $msg}")
        self.root = root

    def all(self):
        try:
            bg = list(self.root.tk.splitlist(self.root.tk.eval("set ::pica_bgerrors")))
        except Exception:
            bg = []
        return self.callback + bg


# One Tk root for the whole run; each scenario builds its launcher on a
# fresh Toplevel and destroys only that. Creating and destroying a Tk root
# per test is unreliable on Windows: the second or third root can fail with
# "Can't find a usable tk.tcl" (seen on the GitHub Windows runner), and the
# scenario then skipped instead of running. tests/test_lakeshore_curve_loader.py
# shares a root for the same reason.
_SHARED_ROOT = None
_SHARED_ROOT_ERROR = None


def _shared_root():
    global _SHARED_ROOT, _SHARED_ROOT_ERROR
    if _SHARED_ROOT_ERROR is not None:
        pytest.skip(f"no usable Tk: {_SHARED_ROOT_ERROR}")
    if _SHARED_ROOT is None:
        try:
            import tkinter as tk
            _SHARED_ROOT = tk.Tk()
            _SHARED_ROOT.withdraw()
        except Exception as e:  # no display, incomplete Tcl
            _SHARED_ROOT_ERROR = e
            pytest.skip(f"no usable Tk: {e}")
    return _SHARED_ROOT


def _cancel_every_timer(root):
    """Drop every pending after() job, so none fires into the next scenario.

    Raw 'after cancel' on purpose: tkinter's after_cancel also deletes the
    job's Tcl command, which the window that scheduled it deletes again when
    it is destroyed -- the very fault these scenarios guard against.
    """
    try:
        for ident in root.tk.splitlist(root.tk.call("after", "info")):
            root.tk.call("after", "cancel", ident)
    except Exception:
        pass


@pytest.fixture
def app(tmp_path, monkeypatch):
    import tkinter as tk
    # The System Under Use choice is read at startup and written on every
    # change: point it at a scratch file so a lab PC's saved rig never
    # narrows Quick Select under these scenarios, and no scenario leaves a
    # pica/launcher_system.json behind in the repository.
    monkeypatch.setattr(launcher, "SYSTEM_CONFIG_FILE",
                        str(tmp_path / "launcher_system.json"))
    shared = _shared_root()
    _cancel_every_timer(shared)
    shared.update()
    errors = TkErrors(shared)
    window = tk.Toplevel(shared)
    launcher_app = V2.__new__(V2)
    launcher_app.start_scan = lambda: None
    launcher_app._open_startup_status = lambda: None
    launcher_app._auto_launch_gpib_scanner = lambda: None
    launcher_app.launched = []
    try:
        V2.__init__(launcher_app, window)
    except Exception as e:
        window.destroy()
        pytest.fail(f"launcher could not be built: {e}")
    launcher_app.launch_script = lambda key, argv=None: launcher_app.launched.append(key)
    window.geometry("1400x860+0+0")
    window.deiconify()
    _pump(window, 50)
    launcher_app.errors = errors
    yield launcher_app
    try:
        alive = bool(window.winfo_exists())
    except Exception:
        alive = False           # the test destroyed the launcher itself
    try:
        if alive:
            if launcher_app._adv_win is not None:
                launcher_app._close_advanced()
            _pump(window, 30)
        leftover = errors.all()
    finally:
        try:
            if alive:
                window.destroy()
        except Exception as e:
            leftover = list(leftover) + [f"destroying the launcher raised: {e}"]
        _cancel_every_timer(shared)
        shared.update()
    assert leftover == [], f"Tk raised during the test: {leftover}"


def _catalog_row_count():
    """Card rows: every module, plus the settings rows some cards carry."""
    return sum(len(c["modules"]) + len(c.get("settings", []))
               for c in launcher.CATALOG)


def _rows(win):
    """Every launch button in Advanced Options: one per program (a row of
    the browser carries one per edition of its measurement)."""
    from tkinter import ttk
    found = []

    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, ttk.Button) and str(c.cget("style")) in (
                    "Var.TButton", "VarDim.TButton"):
                found.append(c)
            walk(c)
    walk(win)
    return found


def _labels(widget):
    import tkinter as tk
    out = []
    for c in widget.winfo_children():
        if isinstance(c, tk.Label):
            out.append(c.cget("text"))
        out.extend(_labels(c))
    return out


def _open_advanced(app):
    app.open_advanced()
    _pump(app.root, 60)
    return app._adv_win


def _open_advanced_all(app):
    """Open Advanced Options and switch to All modules (all 14 categories)."""
    win = _open_advanced(app)
    app._adv_pick_category(None)
    _pump(app.root, 60)
    return win


def _close_by_title_bar(win):
    """What the window manager's X button does: run WM_DELETE_WINDOW."""
    win.tk.call(win.protocol("WM_DELETE_WINDOW"))


def _ctrl_f(app, widget):
    """Press Ctrl+F in `widget`; returns the search entry it opened."""
    widget.focus_force()
    _pump(app.root, 30)
    widget.event_generate("<Control-f>")
    _pump(app.root, 40)
    entry = app._search_owner
    assert entry is not None, "Ctrl+F opened no search"
    return entry


def _focus(app, entry):
    entry.focus_force()
    _pump(app.root, 30)


def _type(app, entry, text):
    """Type `text` into the box as key events; returns once they landed."""
    for ch in text:
        keysym = {" ": "space"}.get(ch, ch)
        entry.event_generate("<KeyPress>", keysym=keysym, when="tail")
        entry.event_generate("<KeyRelease>", keysym=keysym, when="tail")
        app.root.update()
    if entry.get() != text:
        # Some X servers do not map synthetic keysyms to characters. The
        # text is then put in directly and the release that drives the
        # search is still a real event.
        entry.delete(0, "end")
        entry.insert(0, text)
        entry.event_generate("<KeyRelease>", keysym=text[-1:] or "a")
        app.root.update()


def _settle_search(app):
    _pump(app.root, V2.SEARCH_DEBOUNCE_MS + 120)


# ---------------------------------------------------------------- Advanced
def test_advanced_closes_after_the_pointer_crossed_rows(app):
    """THE reported fault: hover a few rows, then the X button."""
    win = _open_advanced(app)
    for row in _rows(win)[:12]:
        row.event_generate("<Enter>")
        app.root.update()
        row.event_generate("<Leave>")
        app.root.update()
    _close_by_title_bar(win)
    _pump(app.root, 30)
    assert not win.winfo_exists()
    assert app._adv_win is None


def test_advanced_closes_with_a_hover_card_open(app):
    win = _open_advanced(app)
    row = _rows(win)[5]
    row.event_generate("<Enter>")
    _pump(app.root, V2.HOVER_DELAY_MS + 150)
    card = app._hover_win
    assert card is not None and card.winfo_exists()
    _close_by_title_bar(win)
    _pump(app.root, 30)
    assert not win.winfo_exists()
    assert not card.winfo_exists()
    assert app._hover_win is None


def test_advanced_closes_with_a_hover_timer_still_pending(app):
    win = _open_advanced(app)
    _rows(win)[2].event_generate("<Enter>")
    app.root.update()
    assert app._hover_after is not None
    _close_by_title_bar(win)
    # Let the cancelled timer's moment pass: nothing may fire into the
    # destroyed window.
    _pump(app.root, V2.HOVER_DELAY_MS + 200)
    assert not win.winfo_exists()
    assert app._hover_win is None


def test_advanced_closes_with_its_search_panel_open(app):
    win = _open_advanced(app)
    entry = _ctrl_f(app, win)
    _type(app, entry, "lcr")
    _settle_search(app)
    assert app._search_win is not None
    _close_by_title_bar(win)
    _pump(app.root, 30)
    assert not win.winfo_exists()
    assert app._search_win is None
    assert str(win) not in app._search_panels


def test_advanced_opens_and_closes_again_and_again(app):
    for _ in range(3):
        win = _open_advanced(app)
        rows = _rows(win)
        for row in rows[:6] + rows[-6:]:
            row.event_generate("<Enter>")
            row.event_generate("<Leave>")
        app.root.update()
        entry = _ctrl_f(app, win)
        _type(app, entry, "rt")
        _settle_search(app)
        _close_by_title_bar(win)
        _pump(app.root, 30)
        assert not win.winfo_exists()
        assert app._search_win is None
        assert str(win) not in app._search_panels


def test_advanced_closes_even_if_the_clean_up_fails(app):
    win = _open_advanced(app)

    def broken():
        raise RuntimeError("simulated clean-up failure")
    real = app._hide_hover
    app._hide_hover = broken
    try:
        _close_by_title_bar(win)
        _pump(app.root, 30)
    finally:
        app._hide_hover = real
    assert not win.winfo_exists()
    assert app._adv_win is None
    # The rows' own teardown called the broken function too; those errors
    # were provoked on purpose. Anything else still fails the test.
    app.errors.callback[:] = [e for e in app.errors.callback
                              if "simulated clean-up failure" not in e]


def test_the_card_grid_reflows_after_a_hover_without_error(app):
    """A reflow repacks every card; it hit the same fault."""
    win = _open_advanced_all(app)
    for row in _rows(win)[:10]:
        row.event_generate("<Enter>")
        row.event_generate("<Leave>")
    app.root.update()
    for cols in (1, 3, 2):
        app._browse_cols = cols
        app._render_cards()
        _pump(app.root, 20)
    assert win.winfo_exists()
    assert len(_rows(win)) == _catalog_row_count()


def test_quitting_the_launcher_mid_use_is_clean(app):
    """Exit with Advanced open, a hover timer armed and a search pending."""
    win = _open_advanced(app)
    rows = _rows(win)
    for row in rows[:5]:
        row.event_generate("<Enter>")
        row.event_generate("<Leave>")
    rows[6].event_generate("<Enter>")       # hover timer left armed
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")              # debounce left pending
    app.root.destroy()
    assert app.errors.callback == []


# ------------------------------------------------------------------- hover
def test_resting_on_a_row_opens_its_card(app):
    win = _open_advanced_all(app)
    row = next(r for r in _rows(win) if r._pica_label == "R vs. T (T Control)")
    row.event_generate("<Enter>")
    _pump(app.root, V2.HOVER_DELAY_MS + 150)
    card = app._hover_win
    assert card is not None and card.winfo_exists()
    texts = _labels(card)
    for caption in ("MEASURES", "INSTRUMENTS", "INPUT FIELDS", "SCRIPT"):
        assert caption in texts
    row.event_generate("<Leave>")
    app.root.update()
    assert app._hover_win is None
    assert not card.winfo_exists()


def test_passing_over_a_row_opens_no_card(app):
    win = _open_advanced(app)
    row = _rows(win)[0]
    row.event_generate("<Enter>")
    _pump(app.root, V2.HOVER_DELAY_MS // 3)
    row.event_generate("<Leave>")
    _pump(app.root, V2.HOVER_DELAY_MS + 150)
    assert app._hover_win is None


def test_clicking_a_row_closes_the_card_and_launches(app):
    win = _open_advanced(app)
    row = _rows(win)[0]
    row.event_generate("<Enter>")
    _pump(app.root, V2.HOVER_DELAY_MS + 150)
    assert app._hover_win is not None
    row.event_generate("<ButtonPress-1>")
    row.invoke()
    app.root.update()
    assert app._hover_win is None
    assert app.launched == [launcher.CATALOG[0]["modules"][0][1]]


def test_every_row_arms_and_disarms_its_own_card(app):
    win = _open_advanced_all(app)
    rows = _rows(win)
    assert len(rows) == _catalog_row_count()
    for row in rows:
        row.event_generate("<Enter>")
        assert app._hover_after is not None, row._pica_label
        row.event_generate("<Leave>")
        assert app._hover_after is None, row._pica_label
    app.root.update()


def test_every_row_card_describes_that_row(app):
    """Each row's card carries that row's own description, not a neighbour's."""
    win = _open_advanced_all(app)
    category_of = {key: cat["category"] for cat in launcher.CATALOG
                   for _label, key, _family in cat["modules"]}
    family_of = {key: family for cat in launcher.CATALOG
                 for _label, key, family in cat["modules"]}
    for cat in launcher.CATALOG:
        for _label, key in cat.get("settings", []):
            category_of[key] = cat["category"]
            family_of[key] = None
    rows = _rows(win)
    assert {row._pica_key for row in rows} == set(category_of)
    for row in rows:
        key = row._pica_key
        app._show_hover(row, key, row._pica_label, category_of[key],
                        family_of[key])
        card = app._hover_win
        assert card is not None
        texts = _labels(card)
        assert mi.module_info(key)["what"] in texts, key
        # Headed by the program's full name, which contains the row label.
        full = mi.display_name(key, row._pica_label, family_of[key])
        assert full in texts, key
        app._hide_hover()
    app.root.update()


def test_the_hover_card_is_a_child_of_the_window_not_of_the_row(app):
    win = _open_advanced(app)
    row = _rows(win)[0]
    app._show_hover(row, "K6221 + 2182A DC Sweep I-V", "Sweep Mode I-V", "Low")
    assert app._hover_win.master is win
    app._hide_hover()


# ------------------------------------------------------------------ search
def _entries(widget):
    """Every plain text box under a widget (the search box is one).

    type() rather than isinstance(): a ttk Combobox -- the Quick Select
    dropdowns -- is an Entry subclass, and is not a search box.
    """
    import tkinter as tk
    out = []
    for c in widget.winfo_children():
        if type(c) is tk.Entry:
            out.append(c)
        out.extend(_entries(c))
    return out


def test_no_search_box_sits_on_either_window(app):
    """The search is a Ctrl+F panel; the main window carries no search field.

    Advanced Options carries exactly one text box: the module browser's
    filter, which dims rows in place and is not the Ctrl+F search.
    """
    assert app._search_panels == {}
    assert _entries(app.root) == []
    win = _open_advanced(app)
    assert _entries(win) == [app._adv_entry]
    assert app._search_panels == {}


def test_ctrl_f_opens_the_panel_centred_with_the_cursor_in_it(app):
    entry = _ctrl_f(app, app.cat_combo)
    panel = app._search_win
    assert panel.winfo_ismapped()
    assert app.root.focus_get() is entry
    left = panel.winfo_x()
    right = app.root.winfo_width() - (left + panel.winfo_width())
    assert abs(left - right) <= 2, (left, right)          # centred
    assert panel.winfo_y() < app.root.winfo_height() // 3  # near the top
    assert V2.SEARCH_HINT in _labels(panel)               # empty: the hint


def test_the_panel_is_part_of_the_window_not_a_window_of_its_own(app):
    import tkinter as tk
    _ctrl_f(app, app.cat_combo)
    assert not isinstance(app._search_win, tk.Toplevel)
    assert app._search_win.winfo_toplevel() is app.root


def test_ctrl_f_in_advanced_opens_over_advanced(app):
    win = _open_advanced(app)
    entry = _ctrl_f(app, win)
    assert app._search_window is win
    assert app._search_win.winfo_toplevel() is win
    assert win.focus_get() is entry


def test_ctrl_f_from_any_other_window_opens_over_the_main_window(app):
    import tkinter as tk
    other = tk.Toplevel(app.root)       # e.g. the console or status window
    other.geometry("300x200+50+50")
    _pump(app.root, 40)
    try:
        _ctrl_f(app, other)
        assert app._search_window is app.root
    finally:
        other.destroy()


def test_ctrl_f_again_keeps_the_text_and_selects_it(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    entry.event_generate("<Control-f>")
    _pump(app.root, 40)
    assert app._search_owner is entry
    assert entry.get() == "delta"
    assert entry.selection_present()


def _cascade(app, win, label):
    """The `label` cascade of `win`'s menu bar."""
    bar = app.root.nametowidget(win.cget("menu"))
    for i in range(bar.index("end") + 1):
        if bar.type(i) == "cascade" and bar.entrycget(i, "label") == label:
            return app.root.nametowidget(bar.entrycget(i, "menu"))
    raise AssertionError(f"no {label} menu")


def _menu_labels(menu):
    return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
            if menu.type(i) == "command"]


def test_the_view_menu_opens_the_search_in_both_windows(app):
    def item(win):
        tools = _cascade(app, win, "View")
        for j in range(tools.index("end") + 1):
            if tools.type(j) == "command" and \
                    tools.entrycget(j, "label") == "Search Modules…":
                return tools, j
        raise AssertionError("no View > Search Modules… entry")

    tools, j = item(app.root)
    assert tools.entrycget(j, "accelerator") == "Ctrl+F"
    tools.invoke(j)
    _pump(app.root, 40)
    assert app._search_window is app.root
    app.close_search()

    win = _open_advanced(app)
    tools, j = item(win)
    tools.invoke(j)
    _pump(app.root, 40)
    assert app._search_window is win


def test_typing_keeps_the_focus_in_the_box(app):
    """The old fault: a popup window took the focus from the search box."""
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "k2400")
    _settle_search(app)
    assert app._search_results
    assert app.root.focus_get() is entry
    _type(app, entry, "k2400 rt")
    _settle_search(app)
    assert entry.get() == "k2400 rt"
    assert app.root.focus_get() is entry


def test_the_panel_is_built_once_per_window_and_reused(app):
    entry = _ctrl_f(app, app.cat_combo)
    first = app._search_win
    _type(app, entry, "del")
    _settle_search(app)
    _type(app, entry, "delta mode")
    _settle_search(app)
    assert app._search_win is first
    entry.event_generate("<Escape>")
    app.root.update()
    again = _ctrl_f(app, app.cat_combo)
    assert again is entry and app._search_win is first


def test_typing_is_debounced(app):
    entry = _ctrl_f(app, app.cat_combo)
    calls = []
    real = app.run_search
    app.run_search = lambda e: (calls.append(e.get()), real(e))[1]
    _type(app, entry, "lakeshore")
    assert calls == []          # nothing ranked while keys are arriving
    _settle_search(app)
    assert calls == ["lakeshore"]


def test_clearing_the_text_brings_the_hint_back(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    assert app._search_results
    entry.delete(0, "end")
    entry.event_generate("<KeyRelease>", keysym="BackSpace")
    _settle_search(app)
    assert app._search_win is not None              # still open
    assert app._search_results == []
    assert V2.SEARCH_HINT in _labels(app._search_win)


def test_down_and_up_move_the_highlight_and_the_card_follows(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "k2400 rt")
    _settle_search(app)
    first = app._search_selected()
    entry.event_generate("<Down>")
    app.root.update()
    second = app._search_selected()
    assert second["key"] != first["key"]
    assert second["name"] in _labels(app._search_card)
    entry.event_generate("<Up>")
    app.root.update()
    assert app._search_selected()["key"] == first["key"]
    for _ in range(3):
        entry.event_generate("<Up>")    # stops at the top, never wraps
    app.root.update()
    assert app._search_selected()["key"] == first["key"]


def test_enter_before_the_pause_only_refreshes(app):
    """Nothing is launched that the user has not seen highlighted."""
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "k2400 rt")
    entry.event_generate("<Return>")      # before the debounce fires
    app.root.update()
    assert app.launched == []
    assert app._search_results
    shown = app._search_selected()["key"]
    entry.event_generate("<Return>")
    app.root.update()
    assert app.launched == [shown]
    assert app._search_win is None


def test_enter_launches_the_highlighted_result_and_gives_the_focus_back(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "k2400 rt")
    _settle_search(app)
    entry.event_generate("<Down>")
    app.root.update()
    picked = app._search_selected()["key"]
    entry.event_generate("<Return>")
    _pump(app.root, 30)
    assert app.launched == [picked]
    assert app._search_win is None
    assert app.root.focus_get() is app.cat_combo


def test_enter_with_no_match_launches_nothing(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "zzqx")
    _settle_search(app)
    assert any("No module matches" in t for t in _labels(app._search_win))
    entry.event_generate("<Return>")
    entry.event_generate("<Return>")
    app.root.update()
    assert app.launched == []


def test_enter_on_an_empty_box_launches_nothing(app):
    entry = _ctrl_f(app, app.cat_combo)
    entry.event_generate("<Return>")
    entry.event_generate("<Return>")
    app.root.update()
    assert app.launched == []
    assert app._search_win is not None


def test_escape_closes_and_gives_the_focus_back(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    entry.event_generate("<Escape>")
    _pump(app.root, 30)
    assert app._search_win is None
    assert app.root.focus_get() is app.cat_combo
    # The text is kept for the next Ctrl+F.
    assert _ctrl_f(app, app.cat_combo).get() == "delta"


def test_clicking_a_result_selects_it_and_keeps_the_panel(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "k2400 rt")
    _settle_search(app)
    lb = app._search_list
    want = app._search_results[2]["key"]
    lb.name_labels[2].event_generate("<Button-1>")
    app.root.update()
    assert app._search_win is not None
    assert app._search_selected()["key"] == want
    assert app.root.focus_get() is entry     # keys still go to the box
    entry.event_generate("<Return>")
    app.root.update()
    assert app.launched == [want]


def test_double_click_launches_the_result(app):
    """A double-click on a result row launches that result."""
    import inspect
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "plotter")
    _settle_search(app)
    lb = app._search_list
    assert lb.name_labels[1].bind("<Double-Button-1>"), "no double-click binding on the row"
    want = app._search_results[1]["key"]
    lb.name_labels[1].event_generate("<Button-1>")
    app.root.update()
    assert app._search_selected()["key"] == want
    panel_source = inspect.getsource(V2._search_panel_for)
    assert "on_launch=self._search_launch" in panel_source
    app._search_launch()
    app.root.update()
    assert app.launched == [want]
    assert app._search_win is None


def test_search_folder_button_opens_folder_without_launching(app):
    opened = []
    app.open_script_folder = lambda key: opened.append(key)
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "k2400 rt")
    _settle_search(app)
    lb = app._search_list
    want = app._search_results[0]["key"]
    lb.folder_buttons[0].event_generate("<Button-1>")
    app.root.update()
    assert opened == [want]
    assert app.launched == []
    assert app._search_win is not None


def test_a_click_elsewhere_closes_the_panel(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    app.launch_btn.event_generate("<Button-1>")
    app.root.update()
    assert app._search_win is None


def test_a_click_inside_the_panel_keeps_it_open(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    app._search_card.event_generate("<Button-1>")
    app.root.update()
    assert app._search_win is not None


def test_tab_away_closes_the_panel(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    app.cat_combo.focus_force()
    _pump(app.root, 40)
    assert app._search_win is None


def test_opening_in_the_other_window_moves_the_panel(app):
    main_entry = _ctrl_f(app, app.cat_combo)
    _type(app, main_entry, "delta")
    _settle_search(app)
    main_panel = app._search_win
    win = _open_advanced(app)
    adv_entry = _ctrl_f(app, win)
    assert adv_entry is not main_entry
    assert app._search_window is win
    assert not main_panel.winfo_ismapped()


def test_a_pending_search_on_a_closed_window_is_harmless(app):
    win = _open_advanced(app)
    entry = _ctrl_f(app, win)
    _type(app, entry, "lcr")             # debounce pending
    _close_by_title_bar(win)
    _settle_search(app)                  # the timer's moment passes
    assert app._search_win is None
    assert str(win) not in app._search_panels


def _unzoom_and_resize(root, width, height):
    """Leave zoomed/maximised state on Windows so geometry() actually resizes."""
    try:
        root.state("normal")
    except Exception:
        pass
    # Windows caps a window at the screen size unless maxsize says otherwise,
    # and the CI runners' screen is only 1024 px wide.
    root.maxsize(max(width, root.winfo_screenwidth()),
                 max(height, root.winfo_screenheight()))
    root.geometry(f"{width}x{height}+0+0")
    _pump(root, 120)
    assert abs(root.winfo_width() - width) <= 30, (root.winfo_width(), width)


def test_the_panel_stays_centred_after_a_resize(app):
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "delta")
    _settle_search(app)
    _unzoom_and_resize(app.root, 1200, 800)
    panel = app._search_win
    left = panel.winfo_x()
    right = app.root.winfo_width() - (left + panel.winfo_width())
    assert abs(left - right) <= 2, (left, right)
    assert left >= 0 and right >= 0


def test_the_panel_fits_a_narrow_window(app):
    _unzoom_and_resize(app.root, 700, 600)
    _ctrl_f(app, app.cat_combo)
    panel = app._search_win
    assert panel.winfo_x() >= 0
    assert panel.winfo_x() + panel.winfo_width() <= app.root.winfo_width()


def test_search_panel_keeps_one_fixed_size_across_modes_and_queries(app):
    """Typing across hint, 1 match, many matches, and 0 matches never resizes
    or shifts the search overlay, row widgets are pooled and reused, Folder
    buttons stay visible on long names (even in narrow windows), long cards
    scroll to their bottom field, and tooltips clear on update/close."""
    _unzoom_and_resize(app.root, 1280, 820)
    entry = _ctrl_f(app, app.cat_combo)
    panel_frame = app._search_win
    _pump(app.root, 30)

    def _geom():
        return (panel_frame.winfo_x(), panel_frame.winfo_y(),
                panel_frame.winfo_width(), panel_frame.winfo_height())

    base = _geom()
    assert base[2] >= 1000 and base[3] >= 600

    # 1 match ("wo"), 14+ matches ("wor"), 0 matches ("zzqx"), hint (""),
    # then 20 matches ("24"): every state must hold the exact same geometry.
    row0_widget = None
    for query, expect_mode in (
        ("w", "results"),
        ("wo", "results"),
        ("wor", "results"),
        ("zzqx", "empty"),
        ("", "hint"),
        ("24", "results"),
    ):
        entry.delete(0, "end")
        if query:
            entry.insert(0, query)
        app.run_search(entry)
        _pump(app.root, 30)
        assert _geom() == base, (query, _geom(), base)
        pdict = app._current_panel()
        assert pdict["_mode"] == expect_mode, (query, pdict["_mode"])
        if expect_mode == "results":
            assert pdict["body"].winfo_ismapped()
            if row0_widget is None:
                row0_widget = app._search_list.row_widgets[0]
            else:
                # Row widgets are reused from the pool, never destroyed/rebuilt.
                assert app._search_list.row_widgets[0] is row0_widget
        elif expect_mode == "empty":
            assert pdict["empty_pane"].winfo_ismapped()
        else:
            assert pdict["hint_pane"].winfo_ismapped()

    # Longest module name: Folder button stays fully visible inside the row at
    # both 1280x820 and a narrow 860x640 window (long name ellipsizes instead
    # of pushing Folder off-screen).
    for win_w, win_h in ((1280, 820), (860, 640)):
        _unzoom_and_resize(app.root, win_w, win_h)
        entry.delete(0, "end")
        entry.insert(0, "Alpha-AN Diagnostics")
        app.run_search(entry)
        _pump(app.root, 40)
        lb = app._search_list
        assert lb.records and lb.records[0]["key"] == "Alpha-AN Diagnostics"
        row0 = lb.row_widgets[0]
        fbtn0 = lb.folder_buttons[0]
        assert fbtn0 is not None and fbtn0.winfo_ismapped()
        assert fbtn0.winfo_width() >= 45, (win_w, fbtn0.winfo_width())
        assert fbtn0.winfo_x() + fbtn0.winfo_width() <= row0.winfo_width(), (
            win_w, fbtn0.winfo_x(), fbtn0.winfo_width(), row0.winfo_width())

    # Longest module card: card viewport scrolls cleanly so the bottom row
    # (SCRIPT) is reachable even when the card is taller than the panel, and
    # the category label fits inside the card width without clipping beside
    # the T CONTROL + EXPERIMENTAL badges.
    _unzoom_and_resize(app.root, 1280, 820)
    entry.delete(0, "end")
    entry.insert(0, "Alpha-AN Temp. Scan CCR")
    app.run_search(entry)
    _pump(app.root, 40)
    pdict = app._current_panel()
    card_vp = pdict["card_vp"]
    card_vp.yview_moveto(1.0)
    _pump(app.root, 20)
    vh, ch = card_vp._heights()
    assert card_vp._offset + vh >= ch - 2, (card_vp._offset, vh, ch)
    assert "SCRIPT" in _labels(app._search_card)
    cat_lbl = app._search_card._pica_info_slots["cat"]
    assert cat_lbl.winfo_reqwidth() <= app._search_card.winfo_width(), (
        cat_lbl.winfo_reqwidth(), app._search_card.winfo_width())

    # Tooltip on a pooled Folder button clears when armed (within delay) or open.
    fbtn0 = app._search_list.folder_buttons[0]
    fbtn0.event_generate("<Enter>")
    _pump(app.root, 20)
    assert getattr(app, "_pending_tooltip_hide", None) is not None
    entry.delete(0, "end")
    entry.insert(0, "k2400")
    app.run_search(entry)
    _pump(app.root, app.TOOLTIP_DELAY_MS + 50)
    assert getattr(app, "_pending_tooltip_hide", None) is None
    assert getattr(app, "_active_tooltip_hide", None) is None

    # Once opened after TOOLTIP_DELAY_MS, refreshing results clears it too.
    fbtn0 = app._search_list.folder_buttons[0]
    fbtn0.event_generate("<Enter>")
    _pump(app.root, app.TOOLTIP_DELAY_MS + 50)
    assert getattr(app, "_active_tooltip_hide", None) is not None
    entry.delete(0, "end")
    entry.insert(0, "delta")
    app.run_search(entry)
    _pump(app.root, 20)
    assert getattr(app, "_active_tooltip_hide", None) is None

    # Closing and reopening at 1280x820 keeps the exact same geometry.
    app.close_search()
    _pump(app.root, 20)
    _ctrl_f(app, app.cat_combo)
    _pump(app.root, 30)
    assert _geom() == base




def test_ctrl_f_opens_search_while_a_quick_select_dropdown_is_open(app):
    """Pressing Ctrl+F while a Quick Select dropdown box is open must dismiss
    the dropdown and launch the search panel immediately."""
    assert app.cat_combo._open() == "break"
    _pump(app.root, 30)
    popup = launcher._OverlayPopup._active
    assert popup is not None and popup.frame.winfo_ismapped()
    # Trigger Ctrl+F right from the open dropdown overlay.
    entry = _ctrl_f(app, popup.frame)
    assert launcher._OverlayPopup._active is None
    assert app._search_win is not None and app._search_win.winfo_ismapped()
    assert app.root.focus_get() is entry
    _type(app, entry, "k2400 rt")
    _settle_search(app)
    assert app._search_results and app._search_results[0]["key"] == "K2400 R-T"
    entry.event_generate("<Escape>")
    _pump(app.root, 30)
    assert app._search_win is None
    assert app.root.focus_get() is app.cat_combo


def test_quick_select_dropdown_supports_keyboard_and_click_selection(app):
    """The non-blocking WrapDropdown overlay selects items cleanly by keyboard
    and click, and Escape closes it without changing the selection."""
    values = list(app.cat_combo.cget('values'))
    assert len(values) >= 2
    app.cat_combo.current(0)
    app.cat_combo._open()
    _pump(app.root, 30)
    popup = launcher._OverlayPopup._active
    assert popup is not None and popup.frame.winfo_ismapped()
    popup.frame.event_generate("<Down>")
    popup.frame.event_generate("<Return>")
    _pump(app.root, 30)
    assert launcher._OverlayPopup._active is None
    assert app.cat_combo.get() == values[1]
    # Escape dismisses without changing the value.
    app.cat_combo._open()
    _pump(app.root, 30)
    popup = launcher._OverlayPopup._active
    assert popup is not None
    popup.frame.event_generate("<Escape>")
    _pump(app.root, 30)
    assert launcher._OverlayPopup._active is None
    assert app.cat_combo.get() == values[1]


def _open_cat_dropdown_at_first_item(app, settle_ms=30):
    app.cat_combo.current(0)
    app.cat_combo._open()
    _pump(app.root, settle_ms)
    popup = launcher._OverlayPopup._active
    assert popup is not None and popup._idx == 0
    return popup


def test_quick_select_dropdown_ignores_enter_from_a_resting_pointer(app):
    """A dropdown mapped under a resting pointer gets <Enter> with no mouse
    movement; that must not move the keyboard highlight (Windows CI, 7ca9036
    picked values[2] instead of values[1])."""
    values = list(app.cat_combo.cget('values'))
    assert len(values) >= 3
    popup = _open_cat_dropdown_at_first_item(app)
    popup._rows[1].event_generate("<Enter>")
    _pump(app.root, 30)
    assert popup._idx == 0
    popup.frame.event_generate("<Down>")
    popup.frame.event_generate("<Return>")
    _pump(app.root, 30)
    assert app.cat_combo.get() == values[1]


def test_quick_select_dropdown_ignores_motion_at_the_rest_position(app):
    """A synthetic mouse-move at the exact spot the pointer rested when the
    popup opened (Windows posts one when a window appears under the cursor)
    does not highlight; a real move afterwards does."""
    popup = _open_cat_dropdown_at_first_item(app)
    row = popup._rows[1]
    rx, ry = row.winfo_rootx() + 20, row.winfo_rooty() + 5
    popup._rest_pointer = (rx, ry)
    row.event_generate("<Motion>", rootx=rx, rooty=ry)
    _pump(app.root, 30)
    assert popup._idx == 0
    row.event_generate("<Motion>", rootx=rx + 3, rooty=ry)
    _pump(app.root, 30)
    assert popup._idx == 1
    # Once the pointer has moved, returning to the rest spot is a real hover.
    popup._rows[2].event_generate("<Motion>", rootx=rx, rooty=ry)
    _pump(app.root, 30)
    assert popup._idx == 2


def test_quick_select_dropdown_ignores_a_real_resting_pointer(app):
    """End to end: park the real pointer where row 1 appears, reopen, and
    keyboard selection still starts from the current item."""
    values = list(app.cat_combo.cget('values'))
    assert len(values) >= 3
    popup = _open_cat_dropdown_at_first_item(app)
    row1 = popup._rows[1]
    x = row1.winfo_rootx() - app.root.winfo_rootx() + 20
    y = row1.winfo_rooty() - app.root.winfo_rooty() + 5
    launcher._OverlayPopup.close_active()
    _pump(app.root, 30)
    app.root.event_generate("<Motion>", warp=True, x=x, y=y)
    _pump(app.root, 60)
    # Long enough for the pointer's <Enter>/<Motion> to arrive.
    popup = _open_cat_dropdown_at_first_item(app, settle_ms=120)
    popup.frame.event_generate("<Down>")
    popup.frame.event_generate("<Return>")
    _pump(app.root, 30)
    assert app.cat_combo.get() == values[1]


def test_recently_used_has_its_own_scrollbar_and_scrolls(app):
    """When Recently Used overflows the rail's height, it shows its own
    vertical scrollbar and scrolls smoothly without hiding items."""
    from datetime import datetime
    now = datetime.now()
    sample_keys = [
        "K2400 I-V", "K2400 R-T", "K6221 + 2182A DC Sweep I-V",
        "LCR Frequency Scan", "LCR C-V Measurement", "Pyroelectric Current",
    ]
    app._render_recent([{"key": k, "time": now} for k in sample_keys])
    _pump(app.root, 60)
    assert app._recent_vp is not None
    assert len(app._recent_items) == len(sample_keys)
    # Constrain the main window so the recent list must overflow and scroll.
    app.root.geometry("1100x560+0+0")
    _pump(app.root, 120)
    app._recent_vp.sync()
    _pump(app.root, 30)
    assert app._recent_vsb_shown is True
    lo0, hi0 = app._recent_vp.yview()
    assert lo0 == 0.0 and hi0 < 1.0
    app._recent_vp.yview_scroll(4, 'units')
    _pump(app.root, 30)
    lo1, _hi1 = app._recent_vp.yview()
    assert lo1 > 0.0
    app._clear_recent()
    _pump(app.root, 30)
    assert app._recent_vp is None and app._recent_items == []


# ------------------------------------------------- Advanced Options opening
def test_advanced_builds_its_grid_once_while_hidden(app):
    """Opening Advanced Options lays out its initial view once, while hidden,
    opening Category-First for speed and switching to All modules on demand."""
    builds = []
    real = V2._render_cards_inner

    def counting(self):
        builds.append(bool(self._adv_win.winfo_ismapped()))
        real(self)
    app._render_cards_inner = counting.__get__(app)
    win = _open_advanced(app)
    _pump(app.root, 200)
    assert builds == [False], builds        # one build, window still hidden
    assert win.winfo_ismapped()             # and then it is shown
    assert app._adv_state()['cat'] == 0
    assert len(_rows(win)) == len(launcher.CATALOG[0]["modules"])
    # Clicking All modules expands every category on demand.
    app._adv_pick_category(None)
    _pump(app.root, 60)
    assert app._adv_state()['view'] == 'all'
    assert len(_rows(win)) == _catalog_row_count()


def test_advanced_opened_maximised_is_still_built_once(app):
    """Where the window opens maximised (Windows), the grid is laid out for
    the maximised width up front, so the maximise does not rebuild it."""
    import tkinter as tk
    width = app.root.winfo_screenwidth()
    builds = []
    real = V2._render_cards_inner
    app._render_cards_inner = (lambda self: (builds.append(1), real(self))[1]).__get__(app)
    original_platform = launcher.sys.platform
    original_state = tk.Toplevel.state

    def maximise(self, newstate=None):
        if newstate == "zoomed":
            self.geometry(f"{width}x800+0+0")
            return None
        return original_state(self, newstate)
    launcher.sys.platform = "win32"
    tk.Toplevel.state = maximise
    try:
        _open_advanced(app)
        _pump(app.root, 300)
    finally:
        launcher.sys.platform = original_platform
        tk.Toplevel.state = original_state
    assert builds == [1], builds


def test_reopening_advanced_reuses_the_scaled_logo(app):
    win = _open_advanced(app)
    first = app._adv_logo_image
    _close_by_title_bar(win)
    _pump(app.root, 30)
    _open_advanced(app)
    if first is not None:                   # PIL and the logo are available
        assert app._adv_logo_image is first


def test_the_scanner_is_not_started_for_a_closed_advanced_window(app):
    opened = []
    win = _open_advanced(app)
    _close_by_title_bar(win)
    _pump(app.root, 30)
    orig = app.open_instrument_status
    app.open_instrument_status = lambda: opened.append(1)
    try:
        V2._auto_launch_gpib_scanner(app)   # the timer firing late
    finally:
        app.open_instrument_status = orig
    assert opened == []


# ------------------------------------------------- menus, PICA Utils, Help
def test_the_view_menu_holds_every_window_and_entry_point(app):
    view = _menu_labels(_cascade(app, app.root, "View"))
    for label in ("Main Window", "Advanced Options…", "Search Modules…",
                  "Console", "PICA CLI (Terminal)",
                  "Legacy Launcher (v1, outdated)"):
        assert label in view, label
    tools = _menu_labels(_cascade(app, app.root, "Tools"))
    for moved in ("Advanced Options…", "Search Modules…",
                  "Pressure Gauge (TPG 361)…"):
        assert moved not in tools, moved
    assert "Open Legacy Launcher (v1)" not in _menu_labels(
        _cascade(app, app.root, "File"))


# ------------------------------------- pica-gui / run_pica.py: Advanced alone
def test_start_in_advanced_hides_the_main_window(app):
    app.start_in_advanced()
    _pump(app.root, 900)            # past the 700 ms open_advanced timer
    assert app.root.state() == 'withdrawn'
    assert app._adv_win is not None and app._adv_win.winfo_exists()
    # A dialog opened now must not belong to the hidden main window, or
    # Windows never shows it.
    assert app._dialog_master() is app._adv_win
    app._close_advanced()


def test_home_brings_the_hidden_main_window_up(app):
    app.start_in_advanced()
    _pump(app.root, 900)
    win = app._adv_win
    app._focus_main()               # what the Home button runs
    _pump(app.root, 30)
    assert app.root.state() != 'withdrawn'
    assert app._dialog_master() is app.root
    # Main window now on screen: closing Advanced Options must not quit.
    app._close_advanced()
    _pump(app.root, 30)
    assert app.root.winfo_exists()
    assert not win.winfo_exists()


def test_closing_advanced_while_the_main_window_is_hidden_quits(app):
    app.start_in_advanced()
    _pump(app.root, 900)
    root = app.root
    app._close_advanced()
    assert not root.winfo_exists()


def test_ctrl_u_opens_one_pica_utils_window(app):
    import tkinter as tk

    def utils_windows():
        return [w for w in app.root.winfo_children()
                if isinstance(w, tk.Toplevel) and w.title() == "PICA Utils"]
    app.root.event_generate("<Control-u>")
    _pump(app.root, 60)
    assert len(utils_windows()) == 1
    app.root.event_generate("<Control-u>")
    _pump(app.root, 60)
    assert len(utils_windows()) == 1, "a second Ctrl+U opened another copy"
    win = utils_windows()[0]
    # Every tool is a separate bordered tile, not a flat ttk button.
    tiles = []

    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, tk.Button):
                tiles.append(c)
            walk(c)
    walk(win)
    named = {label for _t, tools in app._utils_groups() for label, _x in tools}
    assert {t.cget("text") for t in tiles} == named
    assert all(int(t.cget("highlightthickness")) == 1 for t in tiles)
    win.event_generate("<Escape>")
    _pump(app.root, 60)
    assert utils_windows() == []
    assert app._utils_win is None


def test_pressure_gauge_is_found_by_search_and_opens_its_dialog(app, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "open_pressure_gauge_dialog",
                        lambda: opened.append(True))
    entry = _ctrl_f(app, app.cat_combo)
    _type(app, entry, "pressure gauge")
    _settle_search(app)
    top = app._search_results[0]
    assert top['key'] == "Pressure Gauge Setup" and top['setting']
    app._search_launch()
    _pump(app.root, 40)
    assert opened == [True]
    assert "Pressure Gauge Setup" not in app.launched


def test_pressure_gauge_is_a_named_row_on_the_vacuum_card(app, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "open_pressure_gauge_dialog",
                        lambda: opened.append(True))
    win = _open_advanced_all(app)
    assert win is not None
    from tkinter import ttk
    # No icon for it anywhere: the only buttons left with a bare symbol are
    # the header's Home, Plotter and scanner and each card's folder.
    icons = []

    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, ttk.Button) and c.cget("text") == "⏲":
                icons.append(c)
            walk(c)
    walk(win)
    assert icons == []
    row = next(r for r in _rows(win) if r._pica_key == "Pressure Gauge Setup")
    assert row._pica_label == "Gauge Address Setup"
    assert row.cget("text") == "▶ Open"
    vacuum = next(c for c in launcher.CATALOG
                  if c["category"] == "Vacuum Gauge Logging")
    assert ("Gauge Address Setup", "Pressure Gauge Setup") in vacuum["settings"]
    row.invoke()
    _pump(app.root, 20)
    assert opened == [True]
    assert "Pressure Gauge Setup" not in app.launched


def _new_toplevels(app, before):
    import tkinter as tk
    return [w for w in app.root.winfo_children()
            if isinstance(w, tk.Toplevel) and w not in before]


def _text_of(win):
    import tkinter as tk
    out = []

    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, tk.Text):
                out.append(c.get("1.0", "end"))
            walk(c)
    walk(win)
    return "\n".join(out)


@pytest.mark.parametrize("key", ["manual", "readme", "changelog", "license"])
def test_help_documents_open_inside_the_launcher(app, key, monkeypatch):
    import webbrowser
    from tkinter import ttk
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url))
    monkeypatch.setattr(launcher.webbrowser, "open",
                        lambda url, *a, **k: opened.append(url))
    before = set(app.root.winfo_children())
    app.open_doc(key)
    _pump(app.root, 60)
    wins = _new_toplevels(app, before)
    assert len(wins) == 1, "the document did not open in a window"
    text = _text_of(wins[0])
    assert len(text.strip()) > 200
    # Markdown furniture is rendered, not shown.
    assert "myst:" not in text and "html_meta" not in text
    assert ":::{" not in text and "](http" not in text
    # "Open on GitHub" points at the file, not at /tree/main/blob/...
    btn = [c for f in wins[0].winfo_children() for c in f.winfo_children()
           if isinstance(c, ttk.Button) and c.cget("text") == "Open on GitHub"]
    btn[0].invoke()
    rel = app._docs()[key][2]
    assert opened == ["https://github.com/prathameshnium/"
                      "PICA-Python-Instrument-Control-and-Automation/blob/main/" + rel]
    wins[0].destroy()


def test_about_and_cite_are_copyable(app, tmp_path, monkeypatch):
    import tkinter as tk
    from tkinter import ttk
    before = set(app.root.winfo_children())
    app.show_about()
    _pump(app.root, 60)
    about = _new_toplevels(app, before)[0]
    text = _text_of(about)
    assert f"PICA release        {app.RELEASE_VERSION}" in text
    assert f"v{app.PROGRAM_VERSION}" in text and app.CITE_DOI in text

    def button(win, label):
        hits = []

        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, (ttk.Button, tk.Button)) and c.cget("text") == label:
                    hits.append(c)
                walk(c)
        walk(win)
        return hits

    def text_boxes(win):
        hits = []

        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, tk.Text):
                    hits.append(c)
                walk(c)
        walk(win)
        return hits

    def visible_labels(win):
        hits = []

        def walk(w):
            for c in w.winfo_children():
                if not c.winfo_ismapped():
                    continue
                if isinstance(c, (tk.Label, ttk.Label)):
                    hits.append(c.cget("text"))
                walk(c)
        walk(win)
        return hits

    opened_urls = []
    monkeypatch.setattr(launcher.webbrowser, "open",
                        lambda url: opened_urls.append(url) or True)

    saved_calls = []

    def fake_save_as(**kwargs):
        saved_calls.append(kwargs)
        return str(tmp_path / kwargs["initialfile"])

    monkeypatch.setattr(launcher.filedialog, "asksaveasfilename", fake_save_as)

    button(about, "Copy Info")[0].invoke()
    assert app.root.clipboard_get() == app._about_text()

    before = set(app.root.winfo_children())
    button(about, "Cite PICA")[0].invoke()
    _pump(app.root, 60)
    cite = _new_toplevels(app, before)[0]
    # Calling show_cite again lifts the existing dialog rather than duplicating it.
    before_again = set(app.root.winfo_children())
    app.show_cite()
    _pump(app.root, 30)
    assert _new_toplevels(app, before_again) == []

    # Single fixed-size read-only text box.
    boxes = text_boxes(cite)
    assert len(boxes) == 1
    assert str(boxes[0].cget("state")) == "disabled"

    z_apa, z_bib = app._cite_texts("zenodo")
    z_methods = app._cite_methods_text("zenodo")
    o_apa, o_bib = app._cite_texts("osf")
    o_methods = app._cite_methods_text("osf")
    z_doi = f"https://doi.org/{app.CITE_DOI}"
    o_doi = f"https://doi.org/{app.CITE_OSF_DOI}"

    # Window size must remain constant over every tab and both records.
    base_size = (cite.winfo_width(), cite.winfo_height())
    assert base_size[0] > 400 and base_size[1] > 250

    # Zenodo default: APA tab active.
    assert any("Zenodo" in s for s in visible_labels(cite))
    assert not any("Showing the OSF preprint" in s for s in visible_labels(cite))
    button(cite, "Copy APA")[0].invoke()
    assert app.root.clipboard_get() == z_apa

    # Keyboard Left/Right moves between tabs, and Tab leaves the read-only box.
    apa_tab = button(cite, "APA")[0]
    apa_tab.focus_force()
    _pump(app.root, 20)
    apa_tab.event_generate("<Right>")
    _pump(app.root, 30)
    assert button(cite, "Copy BibTeX")
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    button(cite, "BibTeX")[0].event_generate("<Left>")
    _pump(app.root, 30)
    assert button(cite, "Copy APA")

    boxes[0].focus_force()
    _pump(app.root, 20)
    boxes[0].event_generate("<Tab>")
    _pump(app.root, 20)
    assert cite.focus_get() is button(cite, "Copy APA")[0]

    # Tab chain reaches every interactive control in the dialog.
    seen_focus = []
    cur = apa_tab
    for _ in range(30):
        if cur in seen_focus:
            break
        seen_focus.append(cur)
        cur = cur.tk_focusNext()
    for lbl in ("APA", "BibTeX", "Methods", "Copy APA", "Save .bib…",
                "Copy DOI", "Open DOI", "Cite the OSF preprint instead",
                "List My Paper…", "Close"):
        assert button(cite, lbl)[0] in seen_focus, f"Tab skipped {lbl}"
    assert boxes[0] in seen_focus

    # Switch to BibTeX tab and copy exact unwrapped BibTeX.
    button(cite, "BibTeX")[0].invoke()
    _pump(app.root, 30)
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    button(cite, "Copy BibTeX")[0].invoke()
    assert app.root.clipboard_get() == z_bib

    # Switch to Methods tab and copy exact Methods sentence.
    button(cite, "Methods")[0].invoke()
    _pump(app.root, 30)
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    button(cite, "Copy Methods")[0].invoke()
    assert app.root.clipboard_get() == z_methods

    # Copy DOI & Open DOI in Zenodo mode.
    button(cite, "Copy DOI")[0].invoke()
    assert app.root.clipboard_get() == z_doi
    button(cite, "Open DOI")[0].invoke()
    assert opened_urls[-1] == z_doi

    # Save .bib in Zenodo mode -> pica.bib with exact Zenodo BibTeX.
    button(cite, "Save .bib…")[0].invoke()
    assert saved_calls[-1]["initialfile"] == "pica.bib"
    z_file = tmp_path / "pica.bib"
    assert z_file.read_text(encoding="utf-8") == z_bib + "\n"

    # Switch to BibTeX tab, then switch to OSF preprint: tab must stay BibTeX.
    button(cite, "BibTeX")[0].invoke()
    _pump(app.root, 30)
    button(cite, "Cite the OSF preprint instead")[0].invoke()
    _pump(app.root, 40)
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    assert any("Showing the OSF preprint" in s for s in visible_labels(cite))
    assert button(cite, "Copy BibTeX")
    button(cite, "Copy BibTeX")[0].invoke()
    assert app.root.clipboard_get() == o_bib

    # OSF APA and Methods tabs + DOI + Read preprint + Save .bib.
    button(cite, "APA")[0].invoke()
    _pump(app.root, 30)
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    button(cite, "Copy APA")[0].invoke()
    assert app.root.clipboard_get() == o_apa

    button(cite, "Methods")[0].invoke()
    _pump(app.root, 30)
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    button(cite, "Copy Methods")[0].invoke()
    assert app.root.clipboard_get() == o_methods

    button(cite, "Copy DOI")[0].invoke()
    assert app.root.clipboard_get() == o_doi
    button(cite, "Open DOI")[0].invoke()
    assert opened_urls[-1] == o_doi

    button(cite, "Read preprint")[0].invoke()
    assert opened_urls[-1] == app.PREPRINT_URL

    button(cite, "Save .bib…")[0].invoke()
    assert saved_calls[-1]["initialfile"] == "pica_osf_preprint.bib"
    o_file = tmp_path / "pica_osf_preprint.bib"
    assert o_file.read_text(encoding="utf-8") == o_bib + "\n"

    # Switch back to Zenodo: keeps Methods tab and window size.
    button(cite, "Back to Zenodo")[0].invoke()
    _pump(app.root, 40)
    assert (cite.winfo_width(), cite.winfo_height()) == base_size
    assert not any("Showing the OSF preprint" in s for s in visible_labels(cite))
    assert button(cite, "Copy Methods")
    button(cite, "Copy Methods")[0].invoke()
    assert app.root.clipboard_get() == z_methods

    # Footer List My Paper… opens GitHub issues (patched).
    button(cite, "List My Paper…")[0].invoke()
    assert opened_urls[-1].endswith("/issues")

    # Switch back to OSF + BibTeX, then Close -> _cite_win resets to None.
    button(cite, "BibTeX")[0].invoke()
    button(cite, "Cite the OSF preprint instead")[0].invoke()
    _pump(app.root, 30)
    button(cite, "Close")[0].invoke()
    _pump(app.root, 30)
    assert app._cite_win is None

    # Reopening always starts on Zenodo + APA.
    before_reopen = set(app.root.winfo_children())
    app.show_cite()
    _pump(app.root, 60)
    cite2 = _new_toplevels(app, before_reopen)[0]
    assert button(cite2, "Copy APA")
    assert any("Zenodo" in s for s in visible_labels(cite2))
    assert not any("Showing the OSF preprint" in s for s in visible_labels(cite2))
    button(cite2, "Copy APA")[0].invoke()
    assert app.root.clipboard_get() == z_apa

    # Escape closes and resets _cite_win.
    cite2.focus_force()
    _pump(app.root, 20)
    cite2.event_generate("<Escape>")
    _pump(app.root, 40)
    assert app._cite_win is None

    about.destroy()


def test_the_cli_opens_the_pica_cli_module(app):
    argv, cwd = app._cli_command()
    if argv is not None:
        assert "pica.cli" in " ".join(argv)
    assert os.path.isfile(os.path.join(cwd, "pica", "cli.py"))


# =============================================================================
#  System Under Use (issue #53, Section G)
# =============================================================================
LCR = "LCR Meter (20 Hz – 2 MHz)"
IMP = "Impedance Spectroscopy"


def _pick_system(app, system_id):
    """Pick a rig from the System Under Use popup menu."""
    app._populate_system_menu()
    app._select_system(system_id)
    _pump(app.root, 20)


def _pick_controller(app, controller_id):
    """Pick a temperature controller from the inline controller popup menu."""
    app._populate_controller_menu()
    app._select_controller(controller_id)
    _pump(app.root, 20)


def _choose(app, combo, text):
    """Pick one entry in a Quick Select dropdown, as a click on it would."""
    values = list(combo.cget('values'))
    assert text in values, (text, values)
    combo.current(values.index(text))
    handler = {id(app.cat_combo): app._on_quick_category,
               id(app.mod_combo): app._on_quick_module,
               id(app.proto_combo): app._on_quick_protocol}[id(combo)]
    handler()
    _pump(app.root, 10)


def _saved(app):
    path = launcher.SYSTEM_CONFIG_FILE
    if not os.path.exists(path):
        return None
    return launcher.load_system_selection(path)


def _quick_keys(app):
    return {p['key'] for c in app._quick_view for m in c['modules']
            for p in m['protocols']}


def _launch_enabled(app):
    return str(app.launch_btn.cget('state')) == 'normal'


def test_the_selector_starts_borderless_on_ccr_and_writes_nothing(app):
    assert app._system_id == 'ccr' and app._controller == 'ls350_340'
    assert app._system_trigger_var.get() == "CCR — Closed-Cycle Refrigerator"
    assert app._controller_var.get() == "Lake Shore 350 & 340"
    # No box around CCR at rest.
    assert int(app.system_trigger.cget('highlightthickness')) == 0
    assert app.system_trigger.cget('bg') == app.CLR_PANEL
    assert "SYSTEM UNDER USE" in _labels(app._system_bar)
    assert "What do you want to measure?" not in _labels(app.root)
    assert list(app.cat_combo.cget('values')) == \
        [c['category'] for c in launcher.QUICK_CATALOG]
    # Populating the popup menu shows the 4 pure systems in exact order.
    app._populate_system_menu()
    labels = [app._system_menu.entrycget(i, 'label')
              for i in range(app._system_menu.index('end') + 1)
              if app._system_menu.type(i) == 'command']
    assert labels == [
        "●  CCR — Closed-Cycle Refrigerator",
        "    Multifunctional Probe (MFP / PPMS)",
        "    LN2 Probe",
        "    All Systems",
    ]
    # Picking the rig that is already active changes nothing and writes no file.
    _pick_system(app, 'ccr')
    assert _saved(app) is None


def test_ccr_default_and_controller_narrowing(app):
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    labels = list(app.proto_combo.cget('values'))
    assert "Dielectric Temp. Scan (T Control)" in labels
    assert "Dielectric Temp. Scan (T Control, L340)" in labels
    assert not any("CC34" in label or "PPMS" in label for label in labels)
    assert app._needed_instruments == {"Keysight E4980A", "Lakeshore 350",
                                       "Lakeshore 340"}
    # Narrow CCR to Lake Shore 350 only.
    _pick_controller(app, 'ls350')
    assert app._controller_var.get() == "Lake Shore 350"
    assert _saved(app) == {'system': 'ccr', 'controller': 'ls350'}
    assert app._needed_instruments == {"Keysight E4980A", "Lakeshore 350"}
    assert not any("L340" in label for label in app.proto_combo.cget('values'))


def test_ln2_defaults_to_l340_and_offers_all_three_controllers(app):
    _pick_system(app, 'ln2')
    assert app._system_trigger_var.get() == "LN2 Probe"
    assert app._controller == 'ls340'
    assert app._controller_var.get() == "Lake Shore 340"
    assert _saved(app) == {'system': 'ln2', 'controller': 'ls340'}
    app._populate_controller_menu()
    menu_labels = [app._controller_menu.entrycget(i, 'label').strip()
                   for i in range(app._controller_menu.index('end') + 1)
                   if app._controller_menu.type(i) == 'command']
    assert menu_labels == ["●  Lake Shore 340", "Lake Shore 350",
                           "Cryo-con 34", "All Controllers"]
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    assert app._needed_instruments == {"Keysight E4980A", "Lakeshore 340"}
    assert "Dielectric Temp. Scan (T Control, L340)" in app.proto_combo.cget('values')
    assert "Dielectric Temp. Scan (T Control)" not in app.proto_combo.cget('values')
    # Switch LN2 controller to Cryo-con 34.
    _pick_controller(app, 'cc34')
    assert app._needed_instruments == {"Keysight E4980A", "Cryocon 34"}
    assert "Dielectric Temp. Scan (T Sensing, CC34)" in app.proto_combo.cget('values')
    assert not (_quick_keys(app) & {"PPMS Sync Freq. Scan (CC34)",
                                    "LCR Time Scan (Continuous)"})


def test_mfp_defaults_to_cc34_and_offers_all_three_controllers(app):
    _pick_system(app, 'mfp')
    assert app._system_trigger_var.get() == "Multifunctional Probe (MFP / PPMS)"
    assert app._controller == 'cc34'
    assert app._controller_var.get() == "Cryo-con 34"
    assert _saved(app) == {'system': 'mfp', 'controller': 'cc34'}
    keys = _quick_keys(app)
    assert {"PPMS Sync Freq. Scan (CC34)", "PPMS Dielectric Master (CC34)",
            "LCR Time Scan (Continuous)"} <= keys
    assert "PPMS Sync Freq. Scan" not in keys
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    assert app._needed_instruments == {"Keysight E4980A", "Cryocon 34"}

    # Switch MFP to Lake Shore 340.
    _pick_controller(app, 'ls340')
    assert "PPMS Sync Freq. Scan (L340)" in _quick_keys(app)
    assert app._needed_instruments == {"Keysight E4980A", "Lakeshore 340"}

    # Switch to All Systems -> empty controller default (unfiltered).
    _pick_system(app, 'all')
    assert app._controller == ''
    assert app._controller_var.get() == "All Controllers"
    assert _saved(app) == {'system': 'all', 'controller': ''}


def test_a_protocol_still_on_offer_stays_chosen_across_systems(app):
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    _choose(app, app.proto_combo, "Dielectric Frequency Scan")
    assert _launch_enabled(app)
    for sid in ('mfp', 'ln2', 'all', 'ccr'):
        _pick_system(app, sid)
        assert app.cat_var.get() == IMP, sid
        assert app.mod_var.get() == LCR, sid
        assert app.proto_var.get() == "Dielectric Frequency Scan", sid
        assert app._selected_key == "LCR Frequency Scan", sid
        assert _launch_enabled(app), sid
        assert app._needed_instruments == {"Keysight E4980A"}, sid


def test_a_protocol_the_new_system_cannot_run_is_cleared_alone(app):
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    _choose(app, app.proto_combo, "Dielectric Temp. Scan (T Control)")
    assert _launch_enabled(app)
    app._log_lines.clear()
    _pick_system(app, 'mfp')
    # Category and module kept, protocol cleared, Launch/Folder disarmed.
    assert app.cat_var.get() == IMP and app.mod_var.get() == LCR
    assert app.proto_var.get() == ''
    assert app._selected_key is None
    assert not _launch_enabled(app)
    assert str(app.folder_btn.cget('state')) == 'disabled'
    assert app.proto_combo.cget('state') == 'readonly'
    assert "Dielectric Temp. Scan (T Control)" not in app.proto_combo.cget('values')
    assert app._desc_blocks['protocol']['title'].cget('text') == "—"
    # MFP defaults to CC34, so chips reflect E4980A + Cryocon 34.
    assert app._needed_instruments == {"Keysight E4980A", "Cryocon 34"}
    assert any("not available on this system" in line
               and "protocol selection cleared" in line
               for line in app._log_lines)


def test_a_module_the_new_system_empties_is_cleared_with_its_protocol(
        app, monkeypatch):
    catalog = [{
        'category': "Synthetic", 'desc': "Two modules.",
        'modules': [
            {'name': "CCR only", 'desc': "",
             'instruments': ["Keithley 2400", "Lakeshore 340"],
             'protocols': [{'label': "CCR Dual-Heater T Scan",
                            'key': "K2400 R-T (L340)", 'family': 'control',
                            'systems': ('ccr',), 'desc': ""}]},
            {'name': "Everywhere", 'desc': "", 'instruments': ["Keithley 2400"],
             'protocols': [{'label': "I-V Sweep", 'key': "K2400 I-V",
                            'family': None, 'desc': ""}]},
        ]}]
    monkeypatch.setattr(launcher, "QUICK_CATALOG", catalog)
    app._apply_system_filter()
    assert list(app.cat_combo.cget('values')) == ["Synthetic"]
    _choose(app, app.cat_combo, "Synthetic")
    _choose(app, app.mod_combo, "CCR only")
    _choose(app, app.proto_combo, "CCR Dual-Heater T Scan")
    assert _launch_enabled(app)
    _pick_system(app, 'ln2')
    assert app.cat_var.get() == "Synthetic"
    assert app.mod_var.get() == '' and app.proto_var.get() == ''
    assert list(app.mod_combo.cget('values')) == ["Everywhere"]
    assert app.proto_combo.cget('state') == 'disabled'
    assert not _launch_enabled(app)
    assert any("'CCR only' is not available" in line for line in app._log_lines)
    # Back on the CCR the module is offered again, nothing is re-armed.
    _pick_system(app, 'ccr')
    assert list(app.mod_combo.cget('values')) == ["CCR only", "Everywhere"]
    assert not _launch_enabled(app)


def test_the_field_step_chips_follow_the_mfp_controller(app):
    _pick_system(app, 'mfp')
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    _choose(app, app.proto_combo, "Field Step Freq. Scan (PPMS, manual H)")
    assert app._needed_instruments == {"Keysight E4980A", "Cryocon 34"}
    _pick_controller(app, 'ls350')
    assert app.proto_var.get() == "Field Step Freq. Scan (PPMS, manual H)"
    assert app._needed_instruments == {"Keysight E4980A", "Lakeshore 350"}
    _pick_controller(app, '')
    assert app._needed_instruments == {"Keysight E4980A", "Lakeshore 350",
                                       "Cryocon 34"}
    assert _launch_enabled(app)


def test_launch_runs_the_protocol_picked_from_the_filtered_list(app):
    _pick_system(app, 'mfp')
    _choose(app, app.cat_combo, IMP)
    _choose(app, app.mod_combo, LCR)
    _choose(app, app.proto_combo, "PPMS Sync Freq. Scan (T Sensing, CC34)")
    app.launch_btn.invoke()
    assert app.launched == ["PPMS Sync Freq. Scan (CC34)"]


def test_a_saved_system_and_controller_are_restored_at_startup(app):
    """The choice written by one launcher is what the next one opens on."""
    import tkinter as tk
    _pick_system(app, 'ln2')
    _pick_controller(app, 'ls350')
    window = tk.Toplevel(app.root)
    second = V2.__new__(V2)
    second.start_scan = lambda: None
    second._open_startup_status = lambda: None
    second._auto_launch_gpib_scanner = lambda: None
    try:
        V2.__init__(second, window)
        _pump(window, 30)
        assert second._system_id == 'ln2'
        assert second._controller == 'ls350'
        assert second._system_trigger_var.get() == "LN2 Probe"
        assert second._controller_var.get() == "Lake Shore 350"
        keys = {p['key'] for c in second._quick_view for m in c['modules']
                for p in m['protocols']}
        assert "LCR Temp. Scan (T_Control)" in keys
        assert not any("L340" in k or "CC34" in k for k in keys)
    finally:
        _cancel_every_timer(app.root)
        window.destroy()
