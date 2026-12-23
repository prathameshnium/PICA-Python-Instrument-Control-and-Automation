"""
Automatic verbatim console logging for PICA modules launched through
pica.spawn_target / pica.main / Module Workbench / PICA Console.

Three things go into the file: the on-screen console, everything the module
prints to the terminal ([OUT]), and error output ([STDERR]). The [OUT] lines
matter most after a fault: the instrument backends report failed commands and
"heater OFF not confirmed" with print(), which the window never shows.

Kept Tk-free at import time so spawned processes and WarmSpare stay fast;
tkinter is imported only inside install(). Every write is guarded by a lock,
flushed per line, and swallows OSError silently so logging can never disrupt
or abort a measurement.
"""

import atexit
from datetime import datetime
import os
import re
import sys
import threading

NO_LOG_ENV = "PICA_NO_CONSOLE_LOG"
LOG_DIR_ENV = "PICA_LOG_DIR"
LAUNCH_SOURCE_ENV = "PICA_LAUNCH_SOURCE"

CONSOLE_ATTR_NAMES = ("console", "console_widget")
_TS_RE = re.compile(r"^\s*\[\d\d:\d\d:\d\d\]")
_TRACEBACK_MARKERS = (
    "Traceback (most recent call last):",
    "Exception in Tkinter callback",
    "Exception in thread ",
)

_PICA_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_PICA_DIR)

_active_lock = threading.Lock()
_active_session = None
_atexit_registered = False


def logging_enabled():
    """False when PICA_NO_CONSOLE_LOG is truthy (used by pytest and opt-out runs)."""
    return os.environ.get(NO_LOG_ENV, "").strip().lower() not in (
        "1", "true", "yes", "on")


def take_launch_source(default="launcher"):
    """Pop PICA_LAUNCH_SOURCE once so child tools do not inherit it."""
    val = os.environ.pop(LAUNCH_SOURCE_ENV, "").strip()
    return val or default


def _is_source_checkout():
    """True when running from a source checkout rather than site-packages/frozen."""
    if getattr(sys, "frozen", False):
        return False
    parts = [p.lower() for p in os.path.normpath(_PICA_DIR).split(os.sep)]
    if "site-packages" in parts or "dist-packages" in parts:
        return False
    return (os.path.exists(os.path.join(_REPO_ROOT, "pyproject.toml"))
            or os.path.exists(os.path.join(_REPO_ROOT, ".git")))


def _per_user_logs_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "PICA", "logs")
    base = (os.environ.get("XDG_DATA_HOME")
            or os.path.join(os.path.expanduser("~"), ".local", "share"))
    return os.path.join(base, "pica", "logs")


def _probe_writable_dir(path):
    """Verify path can be created and written to by creating a temp file.

    os.access() is unreliable on Windows ACLs, so probe with an actual file.
    """
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(
            path, f".pica_log_probe_{os.getpid()}_{threading.get_ident()}.tmp")
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.close(fd)
        finally:
            try:
                os.unlink(probe)
            except OSError:
                pass
        return True
    except OSError:
        return False


def resolve_log_dir():
    """Return an absolute writable log directory, or None if unavailable."""
    override = os.environ.get(LOG_DIR_ENV, "").strip()
    if override:
        target = os.path.abspath(override)
        return target if _probe_writable_dir(target) else None

    candidates = []
    if _is_source_checkout():
        candidates.append(os.path.join(_PICA_DIR, "logs"))
    candidates.append(_per_user_logs_dir())

    for folder in candidates:
        target = os.path.abspath(folder)
        if _probe_writable_dir(target):
            return target
    return None


def default_logs_folder(create=False):
    """Best folder path for the Launcher's 'Open Console Logs Folder' action."""
    if create:
        writable = resolve_log_dir()
        if writable:
            return writable
    override = os.environ.get(LOG_DIR_ENV, "").strip()
    if override:
        target = os.path.abspath(override)
    elif _is_source_checkout():
        target = os.path.abspath(os.path.join(_PICA_DIR, "logs"))
    else:
        target = os.path.abspath(_per_user_logs_dir())
    if create:
        try:
            os.makedirs(target, exist_ok=True)
            return target
        except OSError:
            return None
    return target


def _safe_stem(script_path):
    stem = os.path.splitext(os.path.basename(script_path))[0] or "module"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    return cleaned or "module"


def _extract_insert_text(chars, args):
    """Extract only text chunks from Tk Text.insert(index, chars, *args).

    Tk's Text.insert accepts alternating (chars, tagList, chars2, tagList2, ...).
    """
    parts = [str(chars)]
    if args:
        for chunk in args[1::2]:
            parts.append(str(chunk))
    return "".join(parts)


class _StderrTee:
    """Tee sys.stderr to the active console log session without disrupting stderr."""

    def __init__(self, orig_stderr, session):
        self._orig = orig_stderr
        self._session = session

    @property
    def encoding(self):
        return getattr(self._orig, "encoding", "utf-8")

    def isatty(self):
        if self._orig is None:
            return False
        try:
            return bool(self._orig.isatty())
        except Exception:
            return False

    def write(self, text):
        s = str(text)
        written = len(s)
        if self._orig is not None:
            try:
                res = self._orig.write(s)
                if isinstance(res, int):
                    written = res
            except Exception:
                pass
        try:
            self._session.write_stderr(s)
        except Exception:
            pass
        return written

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        if self._orig is not None:
            try:
                self._orig.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        if self._orig is not None:
            return getattr(self._orig, name)
        raise AttributeError(name)


class _StdoutTee(_StderrTee):
    """The same for sys.stdout. Under pythonw sys.stdout is None and print()
    goes nowhere; through this tee it still reaches the log."""

    def write(self, text):
        s = str(text)
        written = len(s)
        if self._orig is not None:
            try:
                res = self._orig.write(s)
                if isinstance(res, int):
                    written = res
            except Exception:
                pass
        try:
            self._session.write_stdout(s)
        except Exception:
            pass
        return written


def _version_text(script_path):
    """' | PICA: 1.0.8 | Program: 2.4' for the header. Never raises."""
    out = ""
    try:
        from pica import __version__
        out += f" | PICA: {__version__}"
    except Exception:
        pass
    try:
        with open(script_path, encoding="utf-8", errors="replace") as fh:
            found = re.search(
                r"^\s*PROGRAM_VERSION\s*=\s*[\"']([^\"'\n]+)", fh.read(), re.M)
        if found:
            out += f" | Program: {found.group(1)}"
    except OSError:
        pass
    return out


class ConsoleLogSession:
    """Manages one process's lazily-opened compact verbatim console log file."""

    def __init__(self, script_path, log_dir, source="launcher", staged=False):
        self.script_path = os.path.abspath(script_path)
        self.module_stem = _safe_stem(self.script_path)
        self.log_dir = os.path.abspath(log_dir) if log_dir else None
        self.source = str(source or "launcher")
        self.staged = bool(staged)
        self.pid = os.getpid()
        self.started_dt = datetime.now()
        self._last_date = self.started_dt.date()

        self._lock = threading.RLock()
        self._local = threading.local()
        self._file = None
        self.path = None
        self._closed = False
        self._failed = False
        self._at_bol = True
        self._stderr_bol = True
        self._in_stderr_traceback = False
        self._orig_stderr = None
        self._stderr_tee = None
        self._orig_stdout = None
        self._stdout_tee = None
        self._stdout_partial = {}   # thread id -> text not ended by a newline
        self._announced_staged = False

    def _open_locked(self):
        if self._file is not None:
            return True
        if self._closed or self._failed or not self.log_dir:
            return False

        stamp = self.started_dt.strftime("%Y-%m-%d_%H-%M-%S")
        suffix = "_STAGED" if self.staged else ""
        base = f"{stamp}_{self.module_stem}{suffix}"

        fh = None
        chosen = None
        for idx in range(1, 1000):
            name = f"{base}.txt" if idx == 1 else f"{base}_{idx}.txt"
            candidate = os.path.join(self.log_dir, name)
            try:
                fh = open(candidate, "x", encoding="utf-8-sig",
                          errors="backslashreplace")
                chosen = candidate
                break
            except FileExistsError:
                continue
            except OSError:
                self._failed = True
                return False

        if fh is None:
            self._failed = True
            return False

        self._file = fh
        self.path = chosen
        started_str = self.started_dt.strftime("%Y-%m-%d %H:%M:%S")
        header = (
            f"# PICA Console Log | Module: {self.module_stem}"
            f" | Started: {started_str} | PID: {self.pid}"
            f" | Source: {self.source}{_version_text(self.script_path)}\n"
        )
        try:
            self._file.write(header)
            self._file.flush()
            self._at_bol = True
        except OSError:
            self._abort_locked()
            return False

        if self.staged and not self._announced_staged:
            self._announced_staged = True
            try:
                out = sys.stdout
                if out is not None:
                    out.write(f"Console log: {self.path}\n")
                    out.flush()
            except Exception:
                pass
        return True

    def _abort_locked(self):
        self._failed = True
        fh, self._file = self._file, None
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass

    def _maybe_date_rollover_locked(self):
        if self._file is None:
            return
        today = datetime.now().date()
        if today != self._last_date:
            self._last_date = today
            prefix = "" if self._at_bol else "\n"
            self._file.write(f"{prefix}# --- {today.isoformat()} ---\n")
            self._at_bol = True
            self._stderr_bol = True

    def _write_raw_locked(self, text):
        if not text or self._file is None:
            return
        try:
            self._maybe_date_rollover_locked()
            self._file.write(text)
            self._file.flush()
            self._at_bol = text.endswith("\n")
        except OSError:
            self._abort_locked()

    def _write_marker_locked(self, line):
        """Write a standalone marker/block cleanly after any midnight rollover."""
        if not line or self._file is None:
            return
        try:
            self._maybe_date_rollover_locked()
            if not self._at_bol:
                self._file.write("\n")
                self._at_bol = True
            self._file.write(line)
            self._file.flush()
            self._at_bol = line.endswith("\n")
        except OSError:
            self._abort_locked()

    def write_console(self, text):
        if not text or getattr(self._local, "busy", False):
            return
        with self._lock:
            self._local.busy = True
            try:
                if not self._open_locked():
                    return
                try:
                    self._maybe_date_rollover_locked()
                except OSError:
                    self._abort_locked()
                    return
                payload = text
                if not self._stderr_bol and not self._at_bol:
                    payload = "\n" + payload
                    self._stderr_bol = True
                self._write_raw_locked(payload)
            finally:
                self._local.busy = False

    def write_cleared(self):
        if getattr(self._local, "busy", False):
            return
        with self._lock:
            self._local.busy = True
            try:
                if self._file is None or self._closed or self._failed:
                    return
                ts = datetime.now().strftime("%H:%M:%S")
                self._stderr_bol = True
                self._write_marker_locked(f"# [{ts}] console cleared\n")
            finally:
                self._local.busy = False

    def write_traceback(self, tb_text):
        if not tb_text or getattr(self._local, "busy", False):
            return
        with self._lock:
            self._local.busy = True
            try:
                if not self._open_locked():
                    return
                ts = datetime.now().strftime("%H:%M:%S")
                lines = str(tb_text).splitlines(True)
                out = [f"# [{ts}] startup exception:\n"]
                for line in lines:
                    out.append(f"[STDERR] {line}")
                payload = "".join(out)
                if not payload.endswith("\n"):
                    payload += "\n"
                self._stderr_bol = True
                self._write_marker_locked(payload)
            finally:
                self._local.busy = False

    def write_exit_message(self, message):
        """Record a non-empty string SystemExit message (opens log lazily)."""
        text = str(message).strip()
        if not text or getattr(self._local, "busy", False):
            return
        with self._lock:
            self._local.busy = True
            try:
                if not self._open_locked():
                    return
                ts = datetime.now().strftime("%H:%M:%S")
                out = [f"# [{ts}] exit message:\n"]
                for line in text.splitlines(True):
                    out.append(f"[STDERR] {line}")
                payload = "".join(out)
                if not payload.endswith("\n"):
                    payload += "\n"
                self._stderr_bol = True
                self._write_marker_locked(payload)
            finally:
                self._local.busy = False

    def write_stderr(self, text):
        if not text or getattr(self._local, "busy", False):
            return
        with self._lock:
            self._local.busy = True
            try:
                if self._closed or self._failed:
                    return
                if self._file is None:
                    if any(marker in text for marker in _TRACEBACK_MARKERS):
                        self._in_stderr_traceback = True
                    if not self._in_stderr_traceback:
                        return
                    if not self._open_locked():
                        return
                if not text.strip() and self._stderr_bol:
                    return
                try:
                    self._maybe_date_rollover_locked()
                except OSError:
                    self._abort_locked()
                    return
                out = []
                if not self._at_bol and self._stderr_bol:
                    out.append("\n")
                for chunk in text.splitlines(True):
                    if self._stderr_bol:
                        out.append("[STDERR] ")
                    out.append(chunk)
                    self._stderr_bol = chunk.endswith("\n")
                self._write_raw_locked("".join(out))
            finally:
                self._local.busy = False

    def write_stdout(self, text):
        """Log what a module printed, one whole line at a time.

        print() sends the text and the newline as two writes, and the worker
        thread and the window both print. Lines are therefore put together per
        thread, so two threads never end up inside one line.
        """
        if not text or getattr(self._local, "busy", False):
            return
        with self._lock:
            self._local.busy = True
            try:
                if self._closed or self._failed:
                    return
                me = threading.get_ident()
                lines = (self._stdout_partial.pop(me, "") + text).split("\n")
                if lines[-1]:
                    self._stdout_partial[me] = lines[-1]
                self._write_stdout_lines_locked(lines[:-1])
            finally:
                self._local.busy = False

    def _write_stdout_lines_locked(self, lines):
        out = "".join(f"[OUT] {line.rstrip()}\n" for line in lines
                      if line.strip())
        if out and self._open_locked():
            self._stderr_bol = True
            self._write_marker_locked(out)

    def attach_stdout(self):
        with self._lock:
            if self._stdout_tee is not None:
                return
            self._orig_stdout = sys.stdout
            self._stdout_tee = _StdoutTee(self._orig_stdout, self)
            sys.stdout = self._stdout_tee

    def attach_stderr(self):
        with self._lock:
            if self._stderr_tee is not None:
                return
            self._orig_stderr = sys.stderr
            self._stderr_tee = _StderrTee(self._orig_stderr, self)
            sys.stderr = self._stderr_tee

    def close(self, reason="window closed"):
        global _active_session
        with self._lock:
            prev_busy = getattr(self._local, "busy", False)
            self._local.busy = True
            try:
                if self._closed:
                    return
                partial = list(self._stdout_partial.values())
                self._stdout_partial.clear()
                self._write_stdout_lines_locked(partial)
                self._closed = True
                if self._stdout_tee is not None and sys.stdout is self._stdout_tee:
                    sys.stdout = self._orig_stdout
                self._stdout_tee = None
                if self._stderr_tee is not None and sys.stderr is self._stderr_tee:
                    sys.stderr = self._orig_stderr
                self._stderr_tee = None
                fh, self._file = self._file, None
                if fh is not None and not self._failed:
                    try:
                        ended = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        prefix = "" if self._at_bol else "\n"
                        fh.write(f"{prefix}# Ended: {ended} | {reason}\n")
                        fh.flush()
                    except OSError:
                        pass
                    finally:
                        try:
                            fh.close()
                        except Exception:
                            pass
            finally:
                self._local.busy = prev_busy
        with _active_lock:
            if _active_session is self:
                _active_session = None


def _is_end_index(index):
    return str(index).strip().lower() in ("end", "end-1c")


def _is_full_clear(index1, index2):
    if index2 is None:
        return False
    start = str(index1).strip()
    end = str(index2).strip().lower()
    return start in ("1.0", "0.0") and end in ("end", "end-1c")


def _caller_owns_console(widget):
    """True when the calling method's self/app stores widget on .console or .console_widget."""
    try:
        frame = sys._getframe(3)
    except (ValueError, AttributeError):
        return False
    # Check up to 3 frames in case a thin helper wraps widget.insert().
    for _ in range(3):
        if frame is None:
            break
        loc = frame.f_locals
        for key in ("self", "app"):
            owner = loc.get(key)
            if owner is None or owner is widget:
                continue
            for attr in CONSOLE_ATTR_NAMES:
                try:
                    if getattr(owner, attr, None) is widget:
                        return True
                except Exception:
                    pass
        frame = frame.f_back
    return False


def _is_console_widget(widget, index, text, session):
    if getattr(widget, "_pica_console_log_match", False):
        return True
    if not _is_end_index(index):
        return False
    if _caller_owns_console(widget):
        try:
            widget._pica_console_log_match = True
        except Exception:
            pass
        return True
    if session.staged and _TS_RE.match(text):
        try:
            widget._pica_console_log_match = True
        except Exception:
            pass
        return True
    return False


def _patch_text_for_console_log():
    """Install the outermost Text.insert / Text.delete tee (once per process).

    Must be called AFTER optimize_tk_responsiveness() so this wrapper sits
    outside _patch_text_batched_flush and captures lines synchronously even
    right before widget.destroy().
    """
    try:
        import tkinter
    except Exception:
        return False

    text_cls = getattr(tkinter, "Text", None)
    if text_cls is None:
        return False
    if getattr(text_cls, "_pica_console_log_patched", False):
        return True

    orig_insert = getattr(text_cls, "insert", None)
    orig_delete = getattr(text_cls, "delete", None)
    tcl_error = getattr(tkinter, "TclError", Exception)
    if orig_insert is None:
        return False

    def logged_insert(self, index, chars, *args):
        session = _active_session
        text = None
        should_log = False
        if session is not None:
            try:
                text = _extract_insert_text(chars, args)
                should_log = bool(text) and _is_console_widget(self, index, text, session)
            except Exception:
                should_log = False
        try:
            result = orig_insert(self, index, chars, *args)
        except tcl_error as exc:
            if (should_log and session is not None
                    and "invalid command name" in str(exc).lower()):
                try:
                    session.write_console(text)
                except Exception:
                    pass
            raise
        if should_log and session is not None:
            try:
                session.write_console(text)
            except Exception:
                pass
        return result

    text_cls.insert = logged_insert

    if orig_delete is not None:
        def logged_delete(self, index1, index2=None):
            result = orig_delete(self, index1, index2)
            session = _active_session
            if (session is not None
                    and getattr(self, "_pica_console_log_match", False)
                    and _is_full_clear(index1, index2)):
                try:
                    session.write_cleared()
                except Exception:
                    pass
            return result

        text_cls.delete = logged_delete

    text_cls._pica_console_log_patched = True
    return True


def handle_system_exit(session, exc):
    """Return a clean single-line footer reason for SystemExit and log any message."""
    code = getattr(exc, "code", None)
    if code is None:
        return "window closed"
    if isinstance(code, bool):
        return "exit 1" if code else "window closed"
    if isinstance(code, int):
        return "window closed" if code == 0 else f"exit {code}"
    if isinstance(code, str):
        if code.strip() and session is not None:
            session.write_exit_message(code)
        return "exit 1"
    text = str(code)
    if text.strip() and session is not None:
        session.write_exit_message(text)
    return "exit 1"


def install(script_path, source="launcher", staged=False):
    """Install console auto-logging for the current module process.

    Returns a ConsoleLogSession (or None when disabled or no writable folder
    is available). Never raises.
    """
    global _active_session, _atexit_registered
    if not logging_enabled():
        return None
    try:
        log_dir = resolve_log_dir()
        if not log_dir:
            return None
        prev = _active_session
        if prev is not None:
            prev.close("replaced")
        session = ConsoleLogSession(
            script_path=script_path,
            log_dir=log_dir,
            source=source,
            staged=staged,
        )
        with _active_lock:
            _active_session = session
            need_atexit = not _atexit_registered
            _atexit_registered = True
        _patch_text_for_console_log()
        session.attach_stderr()
        session.attach_stdout()
        if need_atexit:
            atexit.register(close, "window closed")
        return session
    except Exception:
        return None


def close(reason="window closed"):
    """Close the active console log session (if any) with the given reason."""
    session = _active_session
    if session is not None:
        session.close(reason=reason)
