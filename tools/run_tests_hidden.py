#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
===============================================================================
 Run the PICA test suite quietly, with real windows, on a hidden desktop
===============================================================================
 The real-window tests (PICA_REAL_WINDOWS=1) open Tk windows, matplotlib
 figures and dialogs. Run normally, they pop up all over the screen. This
 script creates a separate, invisible Windows desktop and runs pytest there,
 so every window (and every child process a test starts) opens on that
 desktop instead. Nothing appears on your screen; the output goes to a log.

 Usage (from anywhere):
     python tools/run_tests_hidden.py                 # whole suite
     python tools/run_tests_hidden.py tests/test_x.py -k name
     python tools/run_tests_hidden.py --log my.log -- -x

 Everything after the options is passed to pytest. With no pytest
 arguments it runs `tests/ -q -rfE`. A test stuck for more than 5 minutes
 dumps its stack into the log (faulthandler), so a hang shows where it is.

 Notes:
 - Windows only. On other platforms it just runs pytest normally.
 - Sounds (the PC beeper) are not silenced.
 - The log defaults to a time-stamped file in your temp folder; its path is
   printed at the start and the pytest summary at the end.
===============================================================================
"""
import argparse
import ctypes
import os
import re
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PYTEST_ARGS = ["tests/", "-q", "-rfE"]
HANG_DUMP_S = 300   # faulthandler_timeout: stack dump for a test stuck this long


def _pytest_command(pytest_args):
    return [sys.executable, "-B", "-X", "faulthandler", "-m", "pytest",
            "-p", "no:cacheprovider",
            "-o", f"faulthandler_timeout={HANG_DUMP_S}"] + pytest_args


def _run_on_hidden_desktop(cmd, cwd, log_path, env):
    """Start cmd on a new invisible desktop, wait, return its exit code."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GENERIC_ALL = 0x10000000
    GENERIC_WRITE = 0x40000000
    FILE_SHARE_READ_WRITE = 0x3
    CREATE_ALWAYS = 2
    FILE_ATTRIBUTE_NORMAL = 0x80
    STARTF_USESTDHANDLES = 0x100
    CREATE_NO_WINDOW = 0x08000000
    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    INFINITE = 0xFFFFFFFF

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                    ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                    ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                    ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD),
                    ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD),
                    ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE),
                    ("hStdOutput", wintypes.HANDLE),
                    ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD),
                    ("dwThreadId", wintypes.DWORD)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD),
                    ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL)]

    user32.CreateDesktopW.restype = wintypes.HANDLE
    kernel32.CreateFileW.restype = wintypes.HANDLE

    desktop = f"pica_tests_{os.getpid()}"
    hdesk = user32.CreateDesktopW(desktop, None, None, 0, GENERIC_ALL, None)
    if not hdesk:
        raise ctypes.WinError(ctypes.get_last_error())

    hlog = None
    pi = PROCESS_INFORMATION()
    try:
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        hlog = kernel32.CreateFileW(log_path, GENERIC_WRITE,
                                    FILE_SHARE_READ_WRITE, ctypes.byref(sa),
                                    CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, None)
        if not hlog or hlog == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())

        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        si.lpDesktop = desktop
        si.dwFlags = STARTF_USESTDHANDLES
        si.hStdOutput = si.hStdError = hlog

        env_block = ctypes.create_unicode_buffer(
            "".join(f"{k}={v}\0" for k, v in env.items()) + "\0")
        ok = kernel32.CreateProcessW(
            None, ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd)),
            None, None, True, CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
            env_block, cwd, ctypes.byref(si), ctypes.byref(pi))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

        kernel32.WaitForSingleObject(pi.hProcess, INFINITE)
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        return code.value
    finally:
        for h in (pi.hProcess, pi.hThread, hlog):
            if h:
                kernel32.CloseHandle(h)
        user32.CloseDesktop(hdesk)


# pytest's last line, with or without the ===== borders (-q drops them):
# "58 passed in 11.70s", "= 2 failed, 5155 passed, 6 warnings in 1215.77s =",
# "no tests ran in 0.12s"
_RESULT_LINE = re.compile(
    r"(\d+ (passed|failed|errors?|skipped|xfailed|xpassed)|no tests ran)\b.* in \d+(\.\d+)?s")


def _print_summary(log_path, lines=25):
    """Print the end of the log, then pytest's result line.

    Modules print their shutdown messages (atexit) after pytest finishes,
    so the "N passed" line is often not among the last lines of the log;
    it is searched for and printed again at the very end.
    """
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            log = f.read().splitlines()
    except OSError:
        return
    print("\n".join(log[-lines:]))
    result = next((ln for ln in reversed(log) if _RESULT_LINE.search(ln)), None)
    print(f"RESULT: {result.strip(' =') if result else 'no pytest result line found in the log'}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run pytest with real windows on a hidden desktop.")
    parser.add_argument("--log", help="log file (default: temp folder)")
    parser.add_argument("--no-real-windows", action="store_true",
                        help="do not set PICA_REAL_WINDOWS=1")
    args, pytest_args = parser.parse_known_args(argv)
    if pytest_args[:1] == ["--"]:
        pytest_args = pytest_args[1:]
    pytest_args = pytest_args or DEFAULT_PYTEST_ARGS

    env = dict(os.environ)
    if not args.no_real_windows:
        env["PICA_REAL_WINDOWS"] = "1"
    cmd = _pytest_command(pytest_args)

    if sys.platform != "win32":
        print("Not Windows: running pytest normally.")
        return subprocess.call(cmd, cwd=REPO_ROOT, env=env)

    log_path = os.path.abspath(args.log) if args.log else os.path.join(
        tempfile.gettempdir(),
        time.strftime("pica_tests_hidden_%Y%m%d_%H%M%S.log"))
    print(f"Running on a hidden desktop. Log: {log_path}")
    start = time.time()
    code = _run_on_hidden_desktop(cmd, REPO_ROOT, log_path, env)
    print(f"--- finished in {time.time() - start:.0f} s, exit code {code} ---")
    _print_summary(log_path)
    return code


if __name__ == "__main__":
    sys.exit(main())
