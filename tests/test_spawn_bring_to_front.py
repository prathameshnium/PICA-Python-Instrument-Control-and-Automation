"""Launched modules open in front of the launcher (issue #53 R).

pica/spawn_target.py: allow_foreground (launcher side) and
bring_to_front_once / _raise_window (child side). Headless: ctypes and
tkinter are replaced by fakes, so no window is ever made."""
import os
import sys
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from pica import spawn_target                     # noqa: E402


# ---------------------------------------------------------------- fakes
class FakeWidget:
    def __init__(self, fail_on=()):
        self.calls = []
        self.pending = []
        self.fail_on = set(fail_on)

    def _rec(self, name, *args):
        self.calls.append((name,) + args)
        if name in self.fail_on:
            raise RuntimeError(name)

    def lift(self):
        self._rec("lift")

    def attributes(self, *args):
        self._rec("attributes", *args)

    def focus_force(self):
        self._rec("focus_force")

    def after(self, ms, func, *args):
        self._rec("after", ms)
        self.pending.append((func, args))

    def after_idle(self, func, *args):
        self.pending.append((func, args))

    def winfo_toplevel(self):
        return self

    def run_pending(self):
        while self.pending:
            func, args = self.pending.pop(0)
            func(*args)


def _fake_tkinter(monkeypatch, bind_fails=False):
    """A tkinter whose Tk records bind_class handlers instead of binding."""
    handlers = []

    class Tk(FakeWidget):
        def __init__(self, *a, **k):
            FakeWidget.__init__(self)

        def bind_class(self, cls, seq, func, add=None):
            if bind_fails:
                raise RuntimeError("bind_class")
            handlers.append((cls, seq, func, add))

    mod = types.ModuleType("tkinter")
    mod.Tk = Tk
    monkeypatch.setitem(sys.modules, "tkinter", mod)
    monkeypatch.setattr(sys, "platform", "win32")
    return mod, handlers


def _map(handlers, widget):
    for _cls, _seq, func, _add in handlers:
        func(types.SimpleNamespace(widget=widget))


# ------------------------------------------------------- _raise_window
def test_raise_window_lifts_focuses_and_then_clears_topmost():
    w = FakeWidget()
    spawn_target._raise_window(w)
    assert ("lift",) in w.calls
    assert ("attributes", "-topmost", True) in w.calls
    assert ("focus_force",) in w.calls
    assert ("after", spawn_target.FRONT_TOPMOST_MS) in w.calls
    w.run_pending()
    assert w.calls[-1] == ("attributes", "-topmost", False)


def test_raise_window_swallows_errors_and_still_clears_topmost():
    w = FakeWidget(fail_on={"focus_force"})
    spawn_target._raise_window(w)           # must not raise
    w.run_pending()
    assert w.calls[-1] == ("attributes", "-topmost", False)


def test_raise_window_clears_topmost_even_if_after_fails():
    w = FakeWidget(fail_on={"after"})
    spawn_target._raise_window(w)
    assert w.calls[-1] == ("attributes", "-topmost", False)


# ------------------------------------------------- bring_to_front_once
def test_first_window_is_raised_once_only(monkeypatch):
    tk, handlers = _fake_tkinter(monkeypatch)
    spawn_target.bring_to_front_once()
    root = tk.Tk()
    tk.Tk()                                  # a second root adds no binding
    assert {h[0] for h in handlers} == {"Tk", "Toplevel"}
    assert all(h[1] == "<Map>" and h[3] == "+" for h in handlers)
    assert len(handlers) == 2

    _map(handlers, root)
    root.run_pending()
    assert root.calls.count(("attributes", "-topmost", True)) == 1
    assert root.calls[-1] == ("attributes", "-topmost", False)

    # Later windows (dialogs, a restored root) are left alone.
    other = FakeWidget()
    _map(handlers, other)
    _map(handlers, root)
    other.run_pending()
    root.run_pending()
    assert other.calls == []
    assert root.calls.count(("attributes", "-topmost", True)) == 1


def test_child_widget_mapping_does_not_use_up_the_raise(monkeypatch):
    tk, handlers = _fake_tkinter(monkeypatch)
    spawn_target.bring_to_front_once()
    root = tk.Tk()
    child = FakeWidget()
    child.winfo_toplevel = lambda: root
    _map(handlers, child)
    child.run_pending()
    assert child.calls == []
    _map(handlers, root)
    root.run_pending()
    assert ("attributes", "-topmost", True) in root.calls


def test_hook_is_installed_once(monkeypatch):
    tk, _ = _fake_tkinter(monkeypatch)
    spawn_target.bring_to_front_once()
    first = tk.Tk.__init__
    spawn_target.bring_to_front_once()
    assert tk.Tk.__init__ is first


def test_bind_failure_is_swallowed(monkeypatch):
    tk, _ = _fake_tkinter(monkeypatch, bind_fails=True)
    spawn_target.bring_to_front_once()
    tk.Tk()                                  # must not raise


def test_no_op_off_windows(monkeypatch):
    tk, _ = _fake_tkinter(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    original = tk.Tk.__init__
    spawn_target.bring_to_front_once()
    assert tk.Tk.__init__ is original


# ---------------------------------------------------- allow_foreground
def _fake_user32(monkeypatch, fail=False):
    import ctypes
    seen = []

    def allow(pid):
        if fail:
            raise OSError("denied")
        seen.append(pid)
        return 1
    windll = types.SimpleNamespace(
        user32=types.SimpleNamespace(AllowSetForegroundWindow=allow))
    monkeypatch.setattr(ctypes, "windll", windll, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    return seen


def test_allow_foreground_grants_the_child_pid(monkeypatch):
    seen = _fake_user32(monkeypatch)
    spawn_target.allow_foreground(1234)
    spawn_target.allow_foreground(None)
    assert seen == [1234, spawn_target.ASFW_ANY]


def test_allow_foreground_swallows_errors(monkeypatch):
    _fake_user32(monkeypatch, fail=True)
    spawn_target.allow_foreground(1234)     # must not raise


def test_allow_foreground_no_op_off_windows(monkeypatch):
    seen = _fake_user32(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    spawn_target.allow_foreground(1234)
    assert seen == []


# -------------------------------------------------------------- wiring
def _source(*parts):
    with open(os.path.join(REPO, "pica", *parts), encoding="utf-8") as f:
        return f.read()


def test_both_runners_raise_the_first_window():
    """spawn_target's run_script_process and v1's copy stay in step."""
    for src in (_source("spawn_target.py"), _source("main.py")):
        body = src.split("def run_script_process", 1)[1].split("\ndef ", 1)[0]
        assert "bring_to_front_once()" in body


def test_launchers_grant_foreground_after_starting():
    assert "allow_foreground(" in _source("main_v2.py").split(
        "def _spawn_module", 1)[1].split("\ndef ", 1)[0]
    v1 = _source("main.py")
    assert v1.count("_start_in_front(") >= 4    # def + utilities + modules


def test_spawn_module_grants_the_spare_pid(monkeypatch):
    import pica.main_v2 as launcher
    proc = types.SimpleNamespace(pid=4321)
    spare = types.SimpleNamespace(take=lambda path, argv=None: proc)
    seen = []
    monkeypatch.setattr(launcher, "_warm_spare", spare)
    monkeypatch.setattr(launcher, "_warm_spare_root", None)
    monkeypatch.setattr(launcher, "allow_foreground", seen.append)
    assert launcher._spawn_module("x.py") is proc
    assert seen == [4321]
