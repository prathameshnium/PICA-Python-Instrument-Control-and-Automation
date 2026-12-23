"""Tests for automatic verbatim console logging (pica/console_log.py).

Headless tests: tkinter is replaced by a lightweight fake so no real Tk
windows are created. Every test redirects PICA_LOG_DIR into tmp_path and
clears PICA_NO_CONSOLE_LOG so pica/logs/ is never touched.
"""

import ast
from datetime import datetime, timedelta
import io
import os
import sys
import types
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from pica import console_log, spawn_target, staging_manager  # noqa: E402


# ---------------------------------------------------------------- fakes
class FakeTclError(Exception):
    pass


class _FakeText:
    """Minimal tk.Text / ScrolledText stand-in supporting batching + logging."""

    def __init__(self, state="normal"):
        self._state = state
        self._buf = ""
        self._after_seq = 0
        self._after_cbs = {}
        self.destroyed = False

    def cget(self, key):
        if key == "state":
            return self._state
        raise KeyError(key)

    def configure(self, **kwargs):
        if "state" in kwargs:
            self._state = kwargs["state"]

    config = configure

    def insert(self, index, chars, *args):
        if self.destroyed:
            raise FakeTclError("invalid command name (destroyed)")
        parts = [str(chars)]
        for chunk in args[1::2]:
            parts.append(str(chunk))
        self._buf += "".join(parts)

    def delete(self, index1, index2=None):
        if str(index1) == "1.0" and str(index2).lower() in ("end", "end-1c"):
            self._buf = ""

    def get(self, index1, index2=None):
        return self._buf

    def see(self, index):
        pass

    def yview(self):
        return (0.0, 1.0)

    def after_idle(self, func):
        self._after_seq += 1
        tok = f"idle#{self._after_seq}"
        self._after_cbs[tok] = func
        return tok

    def after_cancel(self, tok):
        self._after_cbs.pop(tok, None)

    def destroy(self):
        self.destroyed = True
        self._after_cbs.clear()


def _install_fake_tk(monkeypatch):
    """Install a fresh fake tkinter module in sys.modules with unpatched Text."""
    mod = types.ModuleType("tkinter")
    mod.Text = type("Text", (_FakeText,), {})
    mod.TclError = FakeTclError
    monkeypatch.setitem(sys.modules, "tkinter", mod)
    return mod


def _enable_logging(monkeypatch, tmp_path):
    monkeypatch.delenv(console_log.NO_LOG_ENV, raising=False)
    monkeypatch.setenv(console_log.LOG_DIR_ENV, str(tmp_path))


# ---------------------------------------------------------------- core tests
def test_last_line_before_destroy_kept_outside_batched_flush(monkeypatch, tmp_path):
    """Tee sits OUTSIDE _patch_text_batched_flush so destroy() never drops the final line."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)

    # Order matches spawn_target.run_script_process: batching first, then console_log.
    assert spawn_target._patch_text_batched_flush(fake_tk) is True
    session = console_log.install(
        os.path.join(REPO, "pica", "keithley", "k2400", "IV_K2400_GUI.py"),
        source="launcher",
    )
    assert session is not None
    try:
        class App:
            def __init__(self):
                self.console_widget = fake_tk.Text(state="disabled")

            def log(self, msg):
                self.console_widget.config(state="normal")
                self.console_widget.insert("end", msg)
                self.console_widget.config(state="disabled")

        app = App()
        app.log("[10:00:01] Starting measurement\n")
        # Queued in batched flush; destroy() immediately clears the pending queue.
        app.log("[10:00:02] ERROR just before close\n")
        app.console_widget.destroy()
    finally:
        session.close("window closed")

    assert session.path and os.path.isfile(session.path)
    content = open(session.path, encoding="utf-8-sig").read()
    assert "# PICA Console Log | Module: IV_K2400_GUI" in content
    assert "Source: launcher" in content
    assert "[10:00:01] Starting measurement\n" in content
    assert "[10:00:02] ERROR just before close\n" in content
    assert "| window closed" in content


def test_disabled_freq_text_and_other_panes_ignored(monkeypatch, tmp_path):
    """Editable/disabled non-console Text widgets (freq_text, notes, json_view) are ignored."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install(
        os.path.join(REPO, "pica", "keysight", "Time_Scan_Dielectric_E4980A_GUI.py"),
        source="launcher",
    )
    assert session is not None
    try:
        class App:
            def __init__(self):
                self.freq_text = fake_tk.Text(state="normal")
                self.json_view = fake_tk.Text(state="disabled")
                self.console = fake_tk.Text(state="disabled")

            def populate(self):
                self.freq_text.insert("end", "100, 1000, 10000\n")
                self.freq_text.config(state="disabled")
                self.json_view.config(state="normal")
                self.json_view.insert("end", '{"ok": true}\n')
                self.json_view.config(state="disabled")

            def log(self, line):
                self.console.config(state="normal")
                self.console.insert("end", line)
                self.console.config(state="disabled")

        app = App()
        app.populate()
        assert session.path is None  # Nothing logged yet from non-console panes!
        app.log("[12:00:00] LCR scan started\n")
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert "100, 1000, 10000" not in content
    assert '{"ok": true}' not in content
    assert "[12:00:00] LCR scan started\n" in content


def test_never_disabled_console_captured(monkeypatch, tmp_path):
    """A console that stays state='normal' (like K2400_DirectControl_GUI) is still logged."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install(
        os.path.join(REPO, "pica", "keithley", "k2400", "K2400_DirectControl_GUI.py"),
        source="launcher",
    )
    assert session is not None
    try:
        class DirectApp:
            def __init__(self):
                self.console_widget = fake_tk.Text(state="normal")

            def log(self, msg):
                self.console_widget.insert("end", msg, ("info",))

        app = DirectApp()
        app.log("[14:22:01] Output enabled at 0.0 V\n")
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert "[14:22:01] Output enabled at 0.0 V\n" in content
    assert "('info',)" not in content


def test_insert_alternating_text_and_tags(monkeypatch, tmp_path):
    """insert('end', text1, tag1, text2, tag2) logs only text chunks, not tags."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install("Demo_GUI.py")
    try:
        class App:
            def __init__(self):
                self.console = fake_tk.Text(state="disabled")

            def log(self):
                self.console.insert("end", "[01:02:03] ", "ts", "WARN: drift\n", "warn")

        App().log()
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert "[01:02:03] WARN: drift\n" in content
    assert "warn" not in content.splitlines()[1]


def test_startup_crash_logs_traceback_in_run_script_process(monkeypatch, tmp_path):
    """run_script_process logs full traceback and writes '| exception' on startup crash."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setenv("PICA_NO_TK_OPT", "1")
    monkeypatch.setenv("PICA_NO_AUTO_MAXIMIZE", "1")
    monkeypatch.setattr(sys, "argv", list(sys.argv))

    boom = tmp_path / "Crash_Demo_GUI.py"
    boom.write_text("raise ValueError('bad hardware config')\n", encoding="utf-8")

    # Avoid mutating process cwd permanently during test.
    orig_cwd = os.getcwd()
    try:
        spawn_target.run_script_process(str(boom), source="launcher")
    finally:
        os.chdir(orig_cwd)

    logs = list(tmp_path.glob("*_Crash_Demo_GUI.txt"))
    assert len(logs) == 1
    content = logs[0].read_text(encoding="utf-8-sig")
    assert "startup exception:" in content
    assert "ValueError: bad hardware config" in content
    assert "| exception" in content


def test_staged_crash_logs_traceback_once(monkeypatch, tmp_path):
    """run_staged_process closes the log before fail_staged_run so traceback is logged once."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setenv("PICA_NO_TK_OPT", "1")
    monkeypatch.setenv("PICA_NO_AUTO_MAXIMIZE", "1")
    monkeypatch.setattr(sys, "argv", list(sys.argv))

    boom = tmp_path / "Staged_Boom_GUI.py"
    boom.write_text("raise RuntimeError('staged failure')\n", encoding="utf-8")

    orig_cwd = os.getcwd()
    try:
        try:
            spawn_target.run_staged_process(str(boom))
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("run_staged_process should raise SystemExit(1)")
    finally:
        os.chdir(orig_cwd)

    logs = list(tmp_path.glob("*_Staged_Boom_GUI_STAGED.txt"))
    assert len(logs) == 1
    content = logs[0].read_text(encoding="utf-8-sig")
    assert content.count("Traceback (most recent call last):") == 1
    assert "RuntimeError: staged failure" in content
    assert "| exception" in content


def test_system_exit_and_keyboard_interrupt_footers(monkeypatch, tmp_path):
    """String SystemExit logs the message + exit 1; KeyboardInterrupt logs interrupted."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setenv("PICA_NO_TK_OPT", "1")
    monkeypatch.setenv("PICA_NO_AUTO_MAXIMIZE", "1")
    monkeypatch.setattr(sys, "argv", list(sys.argv))

    s_msg = tmp_path / "Exit_Msg_GUI.py"
    s_msg.write_text("import sys; sys.exit('pyvisa missing\\ninstall NI-VISA')\n", encoding="utf-8")

    s_ki = tmp_path / "CtrlC_GUI.py"
    s_ki.write_text(
        "import tkinter\n"
        "class App:\n"
        "    def __init__(self):\n"
        "        self.console = tkinter.Text()\n"
        "    def go(self):\n"
        "        self.console.insert('end', '[01:02:03] running\\n')\n"
        "App().go()\n"
        "raise KeyboardInterrupt()\n",
        encoding="utf-8",
    )

    orig_cwd = os.getcwd()
    try:
        try:
            spawn_target.run_script_process(str(s_msg))
        except SystemExit as exc:
            assert "pyvisa missing" in str(exc.code)
        try:
            spawn_target.run_script_process(str(s_ki))
        except KeyboardInterrupt:
            pass
    finally:
        os.chdir(orig_cwd)

    msg_logs = list(tmp_path.glob("*_Exit_Msg_GUI.txt"))
    assert len(msg_logs) == 1
    msg_content = msg_logs[0].read_text(encoding="utf-8-sig")
    assert "pyvisa missing" in msg_content
    assert "install NI-VISA" in msg_content
    assert "| exit 1\n" in msg_content

    ki_logs = list(tmp_path.glob("*_CtrlC_GUI.txt"))
    assert len(ki_logs) == 1
    ki_content = ki_logs[0].read_text(encoding="utf-8-sig")
    assert "| interrupted\n" in ki_content


def test_same_thread_reentrant_stderr_never_deadlocks(monkeypatch, tmp_path):
    """A GC __del__ writing to sys.stderr during a locked write must never deadlock."""
    import threading

    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stderr", buf)

    session = console_log.install("Reentrant_GUI.py")
    assert session is not None
    session.write_console("[10:00:00] open file\n")

    orig_write = session._file.write

    def triggering_write(text):
        sys.stderr.write("Exception ignored in: __del__\n")
        return orig_write(text)

    done = threading.Event()
    errors = []

    def worker():
        try:
            with mock.patch.object(session._file, "write", side_effect=triggering_write):
                session.write_console("[10:00:01] still alive\n")
            done.set()
        except Exception as e:
            errors.append(e)

    t = threading.Thread(target=worker, daemon=True)
    try:
        t.start()
        t.join(3.0)
    finally:
        session.close("window closed")

    assert not t.is_alive(), "Deadlock detected on same-thread re-entrant stderr write"
    assert done.is_set() and not errors
    assert "Exception ignored in: __del__" in buf.getvalue()
    assert "[10:00:01] still alive\n" in open(session.path, encoding="utf-8-sig").read()


def test_partial_stderr_does_not_corrupt_next_console_line(monkeypatch, tmp_path):
    """Partial stderr chunk without trailing newline is separated from the next console line."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    session = console_log.install("Partial_GUI.py")
    try:
        session.write_console("[10:00:00] first\n")
        sys.stderr.write("partial warning without newline")
        session.write_console("[10:00:01] second\n")
        # Also verify writelines() is captured through _StderrTee.
        sys.stderr.writelines(["line A\n", "line B\n"])
    finally:
        session.close("window closed")

    lines = open(session.path, encoding="utf-8-sig").read().splitlines()
    assert "[STDERR] partial warning without newline" in lines
    assert "[10:00:01] second" in lines
    assert "[STDERR] line A" in lines
    assert "[STDERR] line B" in lines


def test_oserror_after_partial_stderr_never_raises_attribute_error(monkeypatch, tmp_path):
    """P1 regression: OSError during write_console after partial stderr must not raise AttributeError."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    session = console_log.install("DiskFull_GUI.py")
    try:
        session.write_console("[10:00:00] open\n")
        sys.stderr.write("partial")
        with mock.patch.object(session._file, "write", side_effect=OSError("disk full")):
            session.write_console("[10:00:01] should not raise\n")
        assert session._failed is True
        assert session._file is None
    finally:
        session.close("window closed")


def test_midnight_rollover_preserves_stderr_prefix_and_no_blank_lines(monkeypatch, tmp_path):
    """Midnight rollover after partial stderr keeps [STDERR] prefix and adds no stray blank line."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    session = console_log.install("Overnight_GUI.py")
    try:
        session.write_console("[23:59:58] start\n")
        sys.stderr.write("part1")
        session._last_date = (datetime.now() - timedelta(days=1)).date()
        sys.stderr.write(" part2\n")
    finally:
        session.close("window closed")

    lines = open(session.path, encoding="utf-8-sig").read().splitlines()
    banner = f"# --- {datetime.now().date().isoformat()} ---"
    idx = lines.index(banner)
    assert lines[idx + 1] == "[STDERR]  part2"


def test_handle_system_exit_edge_cases(monkeypatch, tmp_path):
    """Empty string, whitespace, bool, int and object SystemExit codes produce clean footers."""
    _enable_logging(monkeypatch, tmp_path)
    s = console_log.ConsoleLogSession("ExitEdge_GUI.py", str(tmp_path))
    try:
        assert console_log.handle_system_exit(s, SystemExit(None)) == "window closed"
        assert console_log.handle_system_exit(s, SystemExit(0)) == "window closed"
        assert console_log.handle_system_exit(s, SystemExit(False)) == "window closed"
        assert console_log.handle_system_exit(s, SystemExit(True)) == "exit 1"
        assert console_log.handle_system_exit(s, SystemExit(2)) == "exit 2"
        assert console_log.handle_system_exit(s, SystemExit("")) == "exit 1"
        assert console_log.handle_system_exit(s, SystemExit("   ")) == "exit 1"
        assert s.path is None  # empty string must not create a file
        assert console_log.handle_system_exit(s, SystemExit(("bad", "obj"))) == "exit 1"
        assert s.path is not None
    finally:
        s.close("exit 1")


def test_non_destroyed_tcl_error_does_not_log_bogus_text(monkeypatch, tmp_path):
    """Bad-index TclError (not destroyed widget) must not log phantom text."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)

    orig_insert = fake_tk.Text.insert

    def strict_insert(self, index, chars, *args):
        if str(index) == "bogus":
            raise FakeTclError('bad text index "bogus"')
        return orig_insert(self, index, chars, *args)

    fake_tk.Text.insert = strict_insert
    session = console_log.install("BadIdx_GUI.py")
    try:
        class App:
            def __init__(self):
                self.console = fake_tk.Text()

            def run(self):
                self.console.insert("end", "[01:02:03] real\n")
                try:
                    self.console.insert("bogus", "should_not_appear\n")
                except FakeTclError:
                    pass

        App().run()
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert "[01:02:03] real\n" in content
    assert "should_not_appear" not in content


def test_no_tk_opt_and_destroyed_console_still_logged(monkeypatch, tmp_path):
    """PICA_NO_TK_OPT=1 still logs, even if orig_insert raises TclError on a destroyed widget."""
    _enable_logging(monkeypatch, tmp_path)
    monkeypatch.setenv("PICA_NO_TK_OPT", "1")
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install("Destroyed_GUI.py")
    try:
        class App:
            def __init__(self):
                self.console = fake_tk.Text(state="disabled")

            def log_after_destroy(self):
                self.console.insert("end", "[12:00:00] before\n")
                self.console.destroy()
                try:
                    self.console.insert("end", "[12:00:01] last gasp\n")
                except FakeTclError:
                    pass

        App().log_after_destroy()
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert "[12:00:00] before\n" in content
    assert "[12:00:01] last gasp\n" in content


def test_legacy_main_run_script_process_and_source_env_pop(monkeypatch, tmp_path):
    """pica.main.run_script_process logs with legacy-launcher source and pops PICA_LAUNCH_SOURCE."""
    from pica import main as legacy_main

    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setenv("PICA_NO_TK_OPT", "1")
    monkeypatch.setenv("PICA_NO_AUTO_MAXIMIZE", "1")
    monkeypatch.setenv(console_log.LAUNCH_SOURCE_ENV, "custom-src")
    monkeypatch.setattr(sys, "argv", list(sys.argv))

    script = tmp_path / "Legacy_Test_GUI.py"
    script.write_text(
        "import os, tkinter\n"
        "assert 'PICA_LAUNCH_SOURCE' not in os.environ\n"
        "class App:\n"
        "    def __init__(self):\n"
        "        self.console = tkinter.Text()\n"
        "    def run(self):\n"
        "        self.console.insert('end', '[07:00:00] legacy ok\\n')\n"
        "App().run()\n",
        encoding="utf-8",
    )

    orig_cwd = os.getcwd()
    try:
        legacy_main.run_script_process(str(script))
    finally:
        os.chdir(orig_cwd)

    logs = list(tmp_path.glob("*_Legacy_Test_GUI.txt"))
    assert len(logs) == 1
    content = logs[0].read_text(encoding="utf-8-sig")
    assert "Source: custom-src" in content
    assert "[07:00:00] legacy ok\n" in content

    # Also verify explicit source= in spawn_target still pops PICA_LAUNCH_SOURCE.
    monkeypatch.setenv(console_log.LAUNCH_SOURCE_ENV, "stale-parent")
    orig_cwd = os.getcwd()
    try:
        spawn_target.run_script_process(str(script), source="console")
    finally:
        os.chdir(orig_cwd)
    assert console_log.LAUNCH_SOURCE_ENV not in os.environ


def test_run_environment_source_labels_and_folder_selection(monkeypatch, tmp_path):
    """staging_manager.run_environment sets source; site-packages/frozen use per-user dir."""
    env_staged = staging_manager.run_environment(badge=True)
    assert env_staged["PICA_LAUNCH_SOURCE"] == "workbench-staged"
    env_wb = staging_manager.run_environment(badge=False)
    assert env_wb["PICA_LAUNCH_SOURCE"] == "workbench"
    env_custom = staging_manager.run_environment(badge=False, source="custom")
    assert env_custom["PICA_LAUNCH_SOURCE"] == "custom"

    # Frozen & site-packages must select per-user folder, not pica/logs.
    monkeypatch.delenv(console_log.LOG_DIR_ENV, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert console_log._is_source_checkout() is False
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(console_log, "_PICA_DIR",
                        os.path.join("C:\\", "venv", "Lib", "site-packages", "pica"))
    assert console_log._is_source_checkout() is False

    # default_logs_folder(create=True) matches resolve_log_dir() when pica/logs is unwritable.
    fallback_dir = tmp_path / "user_logs"
    monkeypatch.setattr(console_log, "_is_source_checkout", lambda: True)
    monkeypatch.setattr(console_log, "_PICA_DIR", str(tmp_path / "ro_pica"))
    (tmp_path / "ro_pica").mkdir()
    (tmp_path / "ro_pica" / "logs").write_text("file blocking dir", encoding="utf-8")
    monkeypatch.setattr(console_log, "_per_user_logs_dir", lambda: str(fallback_dir))
    resolved = console_log.default_logs_folder(create=True)
    assert resolved == str(fallback_dir)


def test_launcher_open_console_logs_folder(monkeypatch, tmp_path):
    """Launcher v2's open_console_logs_folder opens the resolved logs folder."""
    from pica import main_v2

    _enable_logging(monkeypatch, tmp_path)
    opened = []
    dummy = types.SimpleNamespace(_open_path=lambda p: opened.append(p))
    main_v2.PICALauncherV2.open_console_logs_folder(dummy)
    assert opened == [str(tmp_path)]


def test_line_trim_not_logged_as_clear_but_full_clear_is(monkeypatch, tmp_path):
    """Routine trimming delete('1.0', '1000.0') does not log clear; delete('1.0', 'end') does."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install("Trim_Test_GUI.py")
    try:
        class App:
            def __init__(self):
                self.console = fake_tk.Text(state="disabled")

            def run(self):
                self.console.insert("end", "[09:00:00] line 1\n")
                self.console.delete("1.0", "1000.0")   # trim old lines
                self.console.insert("end", "[09:00:01] line 2\n")
                self.console.delete("1.0", "end")      # explicit clear
                self.console.insert("end", "[09:00:02] line 3\n")

        App().run()
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert content.count("console cleared") == 1
    assert "[09:00:00] line 1\n" in content
    assert "[09:00:01] line 2\n" in content
    assert "[09:00:02] line 3\n" in content


def test_unicode_roundtrip_with_utf8_bom(monkeypatch, tmp_path):
    """Unicode symbols (arrow, micro, ohm) round-trip cleanly with UTF-8 BOM for Notepad."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install("Unicode_GUI.py")
    sample = "[11:11:11] Sweep 0 \u2192 100 \u00b5A | R = 4.2 \u03a9\n"
    try:
        class App:
            def __init__(self):
                self.console = fake_tk.Text()

            def log(self):
                self.console.insert("end", sample)

        App().log()
    finally:
        session.close("window closed")

    raw = open(session.path, "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Notepad
    assert sample in open(session.path, encoding="utf-8-sig").read()


def test_unwritable_folder_never_breaks_module(monkeypatch, tmp_path):
    """Unwritable PICA_LOG_DIR or mid-run OSError degrades silently without raising."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    # Point PICA_LOG_DIR at an existing file (cannot mkdir / write inside it).
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(console_log.LOG_DIR_ENV, str(blocker))

    assert console_log.install("Demo_GUI.py") is None

    # Also verify mid-run OSError is swallowed silently.
    monkeypatch.setenv(console_log.LOG_DIR_ENV, str(tmp_path))
    session = console_log.install("Demo_GUI.py")
    assert session is not None
    try:
        session.write_console("[10:00:00] first\n")
        assert session.path is not None
        with mock.patch.object(session._file, "write", side_effect=OSError("disk full")):
            session.write_console("[10:00:01] fails silently\n")
        assert session._failed is True
        # Subsequent writes remain no-ops and do not raise.
        session.write_console("[10:00:02] ignored\n")
    finally:
        session.close("window closed")


def test_lazy_creation_ignores_stray_stderr_but_logs_traceback(monkeypatch, tmp_path):
    """Stray stderr warning does not create a file; a real traceback does."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stderr", buf)

    session = console_log.install("Quick_Calc_GUI.py")
    assert session is not None
    try:
        sys.stderr.write("DeprecationWarning: harmless noise\n")
        assert session.path is None
        sys.stderr.write("Traceback (most recent call last):\n  File 'x.py', line 1\nRuntimeError: oops\n")
        assert session.path is not None
    finally:
        session.close("window closed")

    content = open(session.path, encoding="utf-8-sig").read()
    assert "DeprecationWarning" not in content
    assert "[STDERR] Traceback (most recent call last):" in content
    assert "[STDERR] RuntimeError: oops" in content
    assert "DeprecationWarning" in buf.getvalue()


def test_pythonw_none_stderr_safe(monkeypatch, tmp_path):
    """pythonw sets sys.stderr = None; teeing must not fail."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)
    monkeypatch.setattr(sys, "stderr", None)

    session = console_log.install("Demo_GUI.py")
    assert session is not None
    try:
        assert sys.stderr.isatty() is False
        sys.stderr.write("Traceback (most recent call last):\nValueError: test\n")
        sys.stderr.flush()
    finally:
        session.close("window closed")

    assert sys.stderr is None
    assert session.path is not None


def test_staged_suffix_stdout_link_and_fallback_timestamp(monkeypatch, tmp_path, capsys):
    """Staged runs get _STAGED suffix, print Console log link once, and match timestamp fallback."""
    _enable_logging(monkeypatch, tmp_path)
    fake_tk = _install_fake_tk(monkeypatch)
    session = console_log.install("My_Staged_GUI.py", source="workbench-staged", staged=True)
    assert session is not None
    try:
        class CustomStagedApp:
            def __init__(self):
                self.custom_log_pane = fake_tk.Text()

            def log(self):
                self.custom_log_pane.insert("end", "[08:15:30] Staged custom console works\n")
                self.custom_log_pane.insert("end", "plain continuation line\n")

        CustomStagedApp().log()
    finally:
        session.close("window closed")

    assert session.path.endswith("_My_Staged_GUI_STAGED.txt")
    out = capsys.readouterr().out
    assert out.count(f"Console log: {session.path}") == 1
    content = open(session.path, encoding="utf-8-sig").read()
    assert "Source: workbench-staged" in content
    assert "[08:15:30] Staged custom console works\n" in content
    assert "plain continuation line\n" in content


def test_overnight_date_rollover_and_collision_suffix(monkeypatch, tmp_path):
    """Overnight runs insert a date banner; same-second collisions get _2."""
    _enable_logging(monkeypatch, tmp_path)
    _install_fake_tk(monkeypatch)

    s1 = console_log.ConsoleLogSession("Same_GUI.py", str(tmp_path))
    s2 = console_log.ConsoleLogSession("Same_GUI.py", str(tmp_path))
    s2.started_dt = s1.started_dt
    s1.write_console("[23:59:59] before midnight\n")
    # Simulate next day on s1
    s1._last_date = (datetime.now() - timedelta(days=1)).date()
    s1.write_console("[00:00:01] after midnight\n")
    s1.close("window closed")

    s2.write_console("[23:59:59] second instance\n")
    s2.close("window closed")

    assert s2.path.endswith("_Same_GUI_2.txt")
    c1 = open(s1.path, encoding="utf-8-sig").read()
    assert f"# --- {datetime.now().date().isoformat()} ---\n" in c1


def test_source_env_popped_and_disabled_flag(monkeypatch, tmp_path):
    """PICA_LAUNCH_SOURCE is popped once; PICA_NO_CONSOLE_LOG=1 disables logging."""
    monkeypatch.setenv(console_log.LAUNCH_SOURCE_ENV, "workbench-staged")
    assert console_log.take_launch_source("launcher") == "workbench-staged"
    assert console_log.take_launch_source("launcher") == "launcher"

    monkeypatch.setenv(console_log.NO_LOG_ENV, "1")
    monkeypatch.setenv(console_log.LOG_DIR_ENV, str(tmp_path))
    assert console_log.install("Demo_GUI.py") is None


def test_warm_spare_prewarm_does_not_install_console_log(monkeypatch, tmp_path):
    """WarmSpare._prewarm must never activate console logging before hand-over."""
    _enable_logging(monkeypatch, tmp_path)
    with mock.patch.object(console_log, "install") as inst:
        spawn_target._prewarm()
    assert not inst.called
    assert list(tmp_path.iterdir()) == []


def test_staging_export_zip_never_includes_pica_logs(tmp_path):
    """Module Workbench context-bundle zip must never include pica/logs/."""
    import inspect
    import zipfile

    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    staging_manager.create_module("Demo_GUI.py", text="print('hi')\n",
                                  staging_dir=str(staging_dir))
    # Plant a sibling logs folder next to staging/ to prove it is never gathered.
    fake_logs = tmp_path / "logs"
    fake_logs.mkdir()
    (fake_logs / "2026-12-22_20-00-00_Demo_GUI.txt").write_text("SECRET_SAMPLE\n", encoding="utf-8")

    out_zip = tmp_path / "bundle.zip"
    staging_manager.export_context_zip(
        str(out_zip), rel_path="Demo_GUI.py", staging_dir=str(staging_dir))
    with zipfile.ZipFile(out_zip) as zf:
        names = zf.namelist()
        assert not any(
            "logs/" in n.replace("\\", "/")
            and "SECRET_SAMPLE" in zf.read(n).decode("utf-8", "ignore")
            for n in names
        )
    assert not any("pica/logs" in n.replace("\\", "/") for n in names)
    src = inspect.getsource(staging_manager.export_context_zip)
    assert "console_log" not in src and "pica/logs" not in src


def test_packaging_and_gitignore_ship_logs_readme_only():
    """MANIFEST.in, pyproject.toml and .gitignore ship only pica/logs/README.txt."""
    manifest = open(os.path.join(REPO, "MANIFEST.in"), encoding="utf-8").read().splitlines()
    assert (manifest.index("recursive-include pica *.py")
            < manifest.index("prune pica/logs")
            < manifest.index("include pica/logs/README.txt"))
    project = open(os.path.join(REPO, "pyproject.toml"), encoding="utf-8").read()
    assert '"pica.logs*"' in project and '"logs/README.txt"' in project
    assert os.path.isfile(os.path.join(REPO, "pica", "logs", "README.txt"))


# ---------------------------------------------------------------- AST guard
def _is_text_widget_call(node):
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in ("ScrolledText", "Text")
    if isinstance(func, ast.Attribute):
        return func.attr in ("ScrolledText", "Text")
    return False


def _printing_session(monkeypatch, tmp_path):
    monkeypatch.delenv("PICA_NO_CONSOLE_LOG", raising=False)
    monkeypatch.setenv("PICA_LOG_DIR", str(tmp_path))
    return console_log.install("Some_Module_GUI.py")


def test_print_reaches_the_log_and_still_reaches_the_terminal(
        monkeypatch, tmp_path, capsys):
    """The backends print "heater OFF UNCONFIRMED"; the window never shows it."""
    before = sys.stdout
    session = _printing_session(monkeypatch, tmp_path)
    try:
        session.write_console("[10:00:00] on screen\n")
        print("CRITICAL: heater OFF UNCONFIRMED")
        print()
        print("no newline yet", end="")
    finally:
        session.close()
    assert sys.stdout is before
    text = open(session.path, encoding="utf-8-sig").read()
    lines = text.splitlines()
    assert lines[1:4] == ["[10:00:00] on screen",
                          "[OUT] CRITICAL: heater OFF UNCONFIRMED",
                          "[OUT] no newline yet"]
    assert "PICA: " in lines[0]
    assert "CRITICAL: heater OFF UNCONFIRMED" in capsys.readouterr().out


def test_printing_threads_never_share_a_line(monkeypatch, tmp_path):
    import threading
    session = _printing_session(monkeypatch, tmp_path)

    def worker(name):
        for n in range(200):
            print(name, n, "end")

    try:
        threads = [threading.Thread(target=worker, args=(f"T{i}",))
                   for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        session.close()
    lines = [x for x in open(session.path, encoding="utf-8-sig").read()
             .splitlines() if x.startswith("[OUT]")]
    assert len(lines) == 800
    assert all(len(x.split()) == 4 and x.endswith(" end") for x in lines)


def test_print_is_logged_without_a_terminal(monkeypatch, tmp_path):
    """pythonw: sys.stdout is None and print() would vanish."""
    monkeypatch.setattr(sys, "stdout", None)
    session = _printing_session(monkeypatch, tmp_path)
    print("said without a terminal")
    session.close()
    assert sys.stdout is None
    assert "[OUT] said without a terminal" in open(
        session.path, encoding="utf-8-sig").read()


def test_every_measurement_gui_uses_standard_console_attribute():
    """Guard: every measurement GUI stores its console Text widget on self.console or self.console_widget.

    If a future measurement module names its console something else, this test
    catches it immediately so automatic console logging never silently misses it.
    """
    pica_root = os.path.join(REPO, "pica")
    skip_dirs = {"staging", "utils", "PPMS", "assets", "local_data", "logs", "__pycache__"}
    missing = []

    for dirpath, dirnames, filenames in os.walk(pica_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for fname in sorted(filenames):
            if not fname.endswith(("_GUI.py", "_GUI_advanced.py")):
                continue
            fpath = os.path.join(dirpath, fname)
            source = open(fpath, encoding="utf-8", errors="replace").read()
            tree = ast.parse(source, filename=fpath)

            found_console = False
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and _is_text_widget_call(node.value):
                    for target in node.targets:
                        if (isinstance(target, ast.Attribute)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "self"
                                and target.attr in console_log.CONSOLE_ATTR_NAMES):
                            found_console = True
                            break
                if found_console:
                    break

            if not found_console:
                rel = os.path.relpath(fpath, REPO).replace(os.sep, "/")
                missing.append(rel)

    assert missing == [], (
        "Measurement GUI(s) without self.console or self.console_widget Text widget: "
        + ", ".join(missing)
    )
