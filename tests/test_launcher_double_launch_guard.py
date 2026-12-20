"""Double/triple-click guard on Launch (issue #53, item S).

Clicking Launch for a module this launcher started, which is still running,
asks "<module> is already running. Launch another?". It must never block a
real launch: no prompt once the earlier window has closed, for a different
module, or for a copy started outside this launcher. Yes always launches.
Runs headless: the process spawn and the dialogs are faked. showerror is
replaced by an AssertionError, so a launch failure fails the test instead of
opening a real dialog that hangs CI (PICA_REAL_WINDOWS=1).
"""
import importlib.util
import os
import sys
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(REPO_ROOT, "pica", filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


v2 = _load("pica_main_v2_double_launch", "main_v2.py")
v1 = _load("pica_main_v1_double_launch", "main.py")


class FakeProc:
    pid = None          # _start_in_front() passes proc.pid to allow_foreground()

    def __init__(self, alive=True):
        self.alive = alive

    def is_alive(self):
        return self.alive

    def start(self):
        pass


def _two_keys():
    keys = [k for k, p in v2.PICALauncherV2.SCRIPT_PATHS.items()
            if os.path.exists(os.path.abspath(p))]
    assert len(keys) >= 2
    return keys[0], keys[1]


# ------------------------------------------------------------- launcher v2
def _v2_app():
    app = object.__new__(v2.PICALauncherV2)
    app.root = object()
    app.launched_processes = []
    app.logged = []
    app.log = app.logged.append
    app._remember_launch = lambda key: None
    return app


def _v2_launch(app, key, answer=True):
    spawned = []

    def spawn(path, argv=None):
        proc = FakeProc()
        spawned.append(proc)
        return proc

    with mock.patch.object(v2, "_spawn_module", side_effect=spawn), \
            mock.patch.object(v2.messagebox, "askyesno",
                              return_value=answer) as ask, \
            mock.patch.object(v2.messagebox, "showerror",
                              side_effect=AssertionError("launch error dialog")):
        app.launch_script(key)
    return spawned, ask


def test_v2_first_launch_does_not_prompt():
    key, _ = _two_keys()
    app = _v2_app()       # nothing started by this launcher (c)
    spawned, ask = _v2_launch(app, key)
    ask.assert_not_called()
    assert len(spawned) == 1
    assert spawned[0].pica_script_key == key


def test_v2_prompt_when_same_module_still_running_yes_launches():
    key, _ = _two_keys()
    app = _v2_app()
    _v2_launch(app, key)
    spawned, ask = _v2_launch(app, key, answer=True)
    ask.assert_called_once()
    assert f"{key} is already running. Launch another?" in ask.call_args[0][1]
    assert ask.call_args.kwargs.get("parent") is app.root
    assert len(spawned) == 1
    assert len(app.launched_processes) == 2


def test_v2_no_does_not_launch_and_logs():
    key, _ = _two_keys()
    app = _v2_app()
    _v2_launch(app, key)
    spawned, ask = _v2_launch(app, key, answer=False)
    ask.assert_called_once()
    assert spawned == []
    assert len(app.launched_processes) == 1
    assert any("skipped" in line for line in app.logged)


def test_v2_triple_click_asks_every_time():
    key, _ = _two_keys()
    app = _v2_app()
    _v2_launch(app, key)
    _, ask2 = _v2_launch(app, key, answer=True)
    _, ask3 = _v2_launch(app, key, answer=False)
    ask2.assert_called_once()
    ask3.assert_called_once()
    assert len(app.launched_processes) == 2


def test_v2_no_prompt_after_window_closed():
    key, _ = _two_keys()
    app = _v2_app()
    first, _ = _v2_launch(app, key)
    first[0].alive = False            # (a) process exited
    spawned, ask = _v2_launch(app, key)
    ask.assert_not_called()
    assert len(spawned) == 1
    assert app.launched_processes == spawned    # exited one pruned


def test_v2_no_prompt_for_a_different_module():
    key, other = _two_keys()
    app = _v2_app()
    _v2_launch(app, key)
    spawned, ask = _v2_launch(app, other)       # (b)
    ask.assert_not_called()
    assert len(spawned) == 1


def test_v2_untagged_process_never_prompts():
    key, _ = _two_keys()
    app = _v2_app()
    app.launched_processes = [FakeProc()]       # e.g. a utility, no key
    _, ask = _v2_launch(app, key)
    ask.assert_not_called()


# ------------------------------------------------------------- launcher v1
def _v1_app():
    app = object.__new__(v1.PICALauncherApp)
    app.root = object()
    app.logged = []
    app.log = app.logged.append
    return app


def _v1_path(key):
    return v1.PICALauncherApp.SCRIPT_PATHS[key]


def _v1_launch(app, path, answer=True):
    spawned = []

    def make(*a, **k):
        proc = FakeProc()
        spawned.append(proc)
        return proc

    with mock.patch.object(v1, "Process", side_effect=make), \
            mock.patch.object(v1.messagebox, "askyesno",
                              return_value=answer) as ask, \
            mock.patch.object(v1.messagebox, "showerror",
                              side_effect=AssertionError("launch error dialog")):
        app.launch_script(path)
    return spawned, ask


def _v1_two_paths():
    paths = [p for p in v1.PICALauncherApp.SCRIPT_PATHS.values()
             if os.path.exists(os.path.abspath(p))]
    return paths[0], paths[1]


def test_v1_guard_yes_no_and_no_prompt_cases():
    path, other = _v1_two_paths()
    app = _v1_app()                              # (c) no launched_processes yet
    first, ask = _v1_launch(app, path)
    ask.assert_not_called()
    assert len(first) == 1

    spawned, ask = _v1_launch(app, path, answer=False)
    ask.assert_called_once()
    assert "is already running. Launch another?" in ask.call_args[0][1]
    assert spawned == []

    spawned, ask = _v1_launch(app, path, answer=True)
    ask.assert_called_once()
    assert len(spawned) == 1

    spawned, ask = _v1_launch(app, other)        # (b)
    ask.assert_not_called()
    assert len(spawned) == 1

    for p in app.launched_processes:             # (a) all windows closed
        p.alive = False
    spawned, ask = _v1_launch(app, path)
    ask.assert_not_called()
    assert len(spawned) == 1
