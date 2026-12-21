"""Regression tests for UTIL-3 DC-bias / hard-reset safety guards
in SCPI_Console_GUI and GPIB_Lifeline_CLI."""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from pica.utils import SCPI_Console_GUI as scpi_gui  # noqa: E402
from pica.utils import GPIB_Lifeline_CLI as lifeline  # noqa: E402


BLOCKED_COMMANDS = [
    "DCV=5",
    "dcv=5",
    "DCE=1",
    "RSTH",
    "MBK;DCV=5",
    "OUTP OFF; DCV=5",
    "MBK; :dce=1; ACV=0",
    ":DCV=5",
    " :DCE=1",
    "::RSTH",
    "DCV=5?",
    "DCE=1?",
    "RSTH=1?",
    "MBK;DCV=5?",
    "DCV?;DCV=5",
    " :DCV 5?",
]


@pytest.mark.parametrize("mod", [scpi_gui, lifeline], ids=["gui", "cli"])
@pytest.mark.parametrize("cmd", BLOCKED_COMMANDS)
def test_blocked_commands_refused_in_all_modes(mod, cmd):
    assert mod.is_blocked_command(cmd, mode="write") is True
    assert mod.is_blocked_command(cmd, mode="query") is True
    assert mod.is_blocked_command(cmd) is True


@pytest.mark.parametrize("mod", [scpi_gui, lifeline], ids=["gui", "cli"])
@pytest.mark.parametrize("cmd", ["DCV?", "dcv?", "DCE?", "RSTH?", ":DCV?", "  RSTH?  "])
def test_exact_readonly_query_allowed_only_in_query_mode(mod, cmd):
    assert mod.is_blocked_command(cmd, mode="query") is False
    assert mod.is_pure_query(cmd, mode="query") is True
    # Clicking Write must NEVER bypass the block because of a trailing '?'.
    assert mod.is_blocked_command(cmd, mode="write") is True
    assert mod.is_pure_query(cmd, mode="write") is False


@pytest.mark.parametrize("mod", [scpi_gui, lifeline], ids=["gui", "cli"])
def test_compound_command_with_query_tail_is_not_pure_query(mod):
    assert mod.is_pure_query("MBK;SYST:ERR?", mode="query") is False
    assert mod.is_pure_query("*IDN?;SYST:ERR?", mode="query") is True
    assert mod.is_blocked_command("*IDN?\nDCV=5?", mode="query") is True
    assert mod.is_blocked_command("*IDN?\r\nRSTH", mode="query") is True
    assert mod.is_pure_query("MBK\nSYST:ERR?", mode="query") is False


def test_gui_gate_write_respects_mode_and_blocks_bypasses():
    app = scpi_gui.PICASCPIConsoleApp.__new__(scpi_gui.PICASCPIConsoleApp)
    logs = []
    app.log = lambda kind, msg: logs.append((kind, msg))

    with patch.object(scpi_gui.messagebox, "askyesno") as ask:
        for cmd in BLOCKED_COMMANDS:
            assert app._gate_write(cmd, mode="write") is False
            assert app._gate_write(cmd, mode="query") is False
        # Exact DCV? allowed in query mode, blocked in write mode.
        assert app._gate_write("DCV?", mode="query") is True
        assert app._gate_write("DCV?", mode="write") is False
        ask.assert_not_called()

        # Non-blocked compound command ending in '?' must ask confirmation.
        ask.return_value = False
        assert app._gate_write("MBK;SYST:ERR?", mode="query") is False
        ask.assert_called_once()


def test_gui_write_only_passes_write_mode():
    app = scpi_gui.PICASCPIConsoleApp.__new__(scpi_gui.PICASCPIConsoleApp)
    app.instrument = MagicMock()
    app.command_entry = MagicMock()
    app.command_entry.get.return_value = "DCV?"
    logs = []
    app.log = lambda kind, msg: logs.append((kind, msg))
    app._run_worker = MagicMock()

    app.write_only()
    app._run_worker.assert_not_called()
    assert any("BLOCKED" in msg for kind, msg in logs if kind == "error")
