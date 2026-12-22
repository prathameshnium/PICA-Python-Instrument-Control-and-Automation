"""
Behavioral, safety, and NI-488.2 protocol tests for pica/utils/GPIB_Lifeline_CLI.py.

Guards the core invariants documented for the raw GPIB lifeline console:
  - Hard blocks on DC bias (DCV/DCE) and hard reset (RSTH), even when
    obfuscated with whitespace, colons, compound ';'/newline chains, or
    trailing '?' disguise.
  - Pure queries send freely; state-changing writes require explicit [y/N]
    confirmation.
  - ':safe' parks a Novocontrol Alpha in documented order: MBK, ACV=0, ZCONSPL=0.
  - Raw NI-488.2 framing: ibdev(board, pad, 0, tmo, eot=1, eos=0), ASCII-only
    writes, EOI padding strip (\x00, \x10), and clean ibonl(handle, 0) close.
"""

import ctypes
import sys
from unittest.mock import MagicMock, patch

import pytest

from pica.utils import GPIB_Lifeline_CLI as cli


# ---------------------------------------------------------------------------
# Safety gate: blocked commands and pure-query detection
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "DCV=5",
    "dcv 1.0",
    "  :DCV=5",
    "DCE=1",
    "RSTH",
    ":rsth",
    "MBK;DCV=5",
    "*IDN?;DCE=1",
    "*IDN?\nDCV=5",
    "DCV=5?",
    "DCE=0?",
    "RSTH=1?",
    "MBK;DCV=5?",
])
def test_blocked_commands_are_refused_in_any_disguise(cmd):
    assert cli.is_blocked_command(cmd, mode="query") is True
    assert cli.is_blocked_command(cmd, mode="write") is True


@pytest.mark.parametrize("cmd", ["DCV?", "DCE?", "RSTH?", "  :dcv? "])
def test_standalone_blocked_queries_allowed_only_in_query_mode(cmd):
    assert cli.is_blocked_command(cmd, mode="query") is False
    assert cli.is_blocked_command(cmd, mode="write") is True


def test_is_pure_query_rejects_write_smuggling_and_write_mode():
    assert cli.is_pure_query("*IDN?", mode="query") is True
    assert cli.is_pure_query("*IDN?;INTTYP?", mode="query") is True
    # Mixed query + write must NOT pass as pure query
    assert cli.is_pure_query("*IDN?;ACV=1", mode="query") is False
    assert cli.is_pure_query("ACV=1;*IDN?", mode="query") is False
    assert cli.is_pure_query("*IDN?", mode="write") is False
    assert cli.is_pure_query("", mode="query") is False
    assert cli.is_blocked_command("", mode="query") is False


# ---------------------------------------------------------------------------
# NI-488.2 status / error formatting and Alpha response decoding
# ---------------------------------------------------------------------------
def test_status_and_error_formatters_and_decode():
    assert "ERR" in cli.sta_text(cli.ERR | cli.TIMO)
    assert "TIMO" in cli.sta_text(cli.ERR | cli.TIMO)
    assert "END" in cli.sta_text(cli.END | cli.CMPL)
    assert "[none]" in cli.sta_text(0)

    assert "ENOL" in cli.iberr_text(2)
    assert "EABO" in cli.iberr_text(6)
    assert "unknown" in cli.iberr_text(999)
    assert "unavailable" in cli.iberr_text(None)

    # Novocontrol Alpha adds NUL and DLE (0x10) padding around EOI replies
    assert cli.decode(b"\x10 NOVOCONTROL ALPHA-AN \r\n\x00\x10") == "NOVOCONTROL ALPHA-AN"


# ---------------------------------------------------------------------------
# RawGpib ctypes wrapper
# ---------------------------------------------------------------------------
class _FakeWinDLL:
    """Minimal stand-in for NI-488.2 DLL exports."""

    def __init__(self, reply=b"ALPHA-AN\r\n\x00", read_sta=cli.END | cli.CMPL,
                 write_sta=cli.CMPL, err_code=0, omit=()):
        self.calls = []
        self._reply = reply
        self._read_sta = read_sta
        self._write_sta = write_sta
        self._err_code = err_code

        if "ibdev" not in omit:
            def ibdev(board, pad, sad, tmo, eot, eos):
                self.calls.append(("ibdev", board, pad, sad, tmo, eot, eos))
                return 7
            self.ibdev = ibdev

        if "ibonl" not in omit:
            def ibonl(ud, v):
                self.calls.append(("ibonl", ud, v))
                return cli.CMPL
            self.ibonl = ibonl

        if "ibwrt" not in omit:
            def ibwrt(ud, payload, length):
                self.calls.append(("ibwrt", ud, bytes(payload), length))
                return self._write_sta
            self.ibwrt = ibwrt

        if "ibrd" not in omit:
            def ibrd(ud, buf, maxlen):
                self.calls.append(("ibrd", ud, maxlen))
                buf[:len(self._reply)] = self._reply
                return self._read_sta
            self.ibrd = ibrd

        def ibtmo(ud, code):
            self.calls.append(("ibtmo", ud, code))
            return cli.CMPL
        self.ibtmo = ibtmo

        def ThreadIberr():
            return self._err_code
        self.ThreadIberr = ThreadIberr

        def ThreadIbcntl():
            return len(self._reply)
        self.ThreadIbcntl = ThreadIbcntl


def test_raw_gpib_framing_read_write_and_non_ascii_guard():
    fake_dll = _FakeWinDLL(reply=b"\x10LSCI,MODEL350\r\n")
    with patch.object(ctypes, "WinDLL", return_value=fake_dll, create=True):
        gpib = cli.RawGpib("fake_gpib.dll")

    # EOI=1, EOS=0 is required by Novocontrol Alpha framing
    handle = gpib.open_device(board=0, pad=10, timeout_code=12)
    assert handle == 7
    assert ("ibdev", 0, 10, 0, 12, 1, 0) in fake_dll.calls

    # ASCII writes pass; non-ASCII raises ValueError without calling ibwrt
    sta = gpib.write(handle, "*IDN?")
    assert not (sta & cli.ERR)
    assert ("ibwrt", 7, b"*IDN?", 5) in fake_dll.calls

    with pytest.raises(ValueError, match="ASCII"):
        gpib.write(handle, "TEMP 300\u00b0K")

    data, rsta = gpib.read(handle, max_len=128)
    assert not (rsta & cli.ERR)
    assert cli.decode(data) == "LSCI,MODEL350"

    gpib.close_device(handle)
    assert ("ibonl", 7, 0) in fake_dll.calls


def test_raw_gpib_reports_read_error_and_missing_exports():
    err_dll = _FakeWinDLL(read_sta=cli.ERR | cli.TIMO, err_code=6)
    with patch.object(ctypes, "WinDLL", return_value=err_dll, create=True):
        gpib = cli.RawGpib("fake_gpib.dll")
    data, sta = gpib.read(7, max_len=64)
    assert data is None
    assert sta & cli.ERR
    assert gpib.error_code() == 6

    broken_dll = _FakeWinDLL(omit=("ibrd",))
    with patch.object(ctypes, "WinDLL", return_value=broken_dll, create=True):
        with pytest.raises(OSError, match="ibrd"):
            cli.RawGpib("broken.dll")


# ---------------------------------------------------------------------------
# Interactive REPL safety enforcement
# ---------------------------------------------------------------------------
def test_repl_blocks_dc_bias_confirms_writes_and_runs_safe_parking(capsys):
    gpib = MagicMock()
    gpib.write.return_value = cli.CMPL
    gpib.read.return_value = (b"ALPHA-AN\r\n", cli.END | cli.CMPL)
    gpib.error_code.return_value = 0

    user_inputs = iter([
        "*IDN?",            # pure query -> sent immediately, no confirmation
        "DCV=5",            # blocked -> never sent
        "MBK;RSTH",         # compound blocked -> never sent
        "ACV=0.5",          # state-changing write -> asks confirmation
        "n",                # declined -> NOT sent
        "ACV=0.5",          # state-changing write -> asks confirmation
        "yes",              # confirmed -> sent once (write-only, no read)
        ":safe",            # documented safe sequence: MBK, ACV=0, ZCONSPL=0
        ":read",            # forced read without writing
        ":quit",            # clean exit
    ])

    with patch("builtins.input", side_effect=lambda _prompt="": next(user_inputs)):
        cli.repl(gpib, handle=7, resource_label="GPIB0::10")

    written = [c.args[1] for c in gpib.write.call_args_list]
    assert written == ["*IDN?", "ACV=0.5", "MBK", "ACV=0", "ZCONSPL=0"]
    # Two reads total: one for *IDN?, one for :read (NOT for write-only ACV=0.5)
    assert gpib.read.call_count == 2

    out = capsys.readouterr().out
    assert "BLOCKED" in out
    assert "not sent" in out
    assert "<< ALPHA-AN" in out


# ---------------------------------------------------------------------------
# CLI argument checks and main() lifecycle
# ---------------------------------------------------------------------------
def test_main_rejects_out_of_range_board_and_address():
    with patch.object(sys, "argv", ["prog", "--address", "0"]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2

    with patch.object(sys, "argv", ["prog", "--address", "5", "--board", "9"]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2


def test_main_no_repl_single_idn_and_closes_handle(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake_dll = _FakeWinDLL(reply=b"NOVOCONTROL,ALPHA-AN\r\n")
    fake_dll_path = tmp_path / "gpib-32.dll"
    fake_dll_path.write_bytes(b"")

    with patch.object(cli.os, "name", "nt"), \
         patch.object(ctypes, "WinDLL", return_value=fake_dll, create=True), \
         patch.object(sys, "argv", [
             "prog", "--address", "10", "--dll", str(fake_dll_path), "--no-repl"
         ]):
        rc = cli.main()

    assert rc == 0
    writes = [c[2] for c in fake_dll.calls if c[0] == "ibwrt"]
    assert writes == [b"*IDN?"]
    assert ("ibonl", 7, 0) in fake_dll.calls

    reports = list(tmp_path.glob("gpib_lifeline_report_*.txt"))
    assert len(reports) == 1
    report_text = reports[0].read_text(encoding="utf-8")
    assert "COMMUNICATION ESTABLISHED" in report_text
    assert "NOVOCONTROL,ALPHA-AN" in report_text
