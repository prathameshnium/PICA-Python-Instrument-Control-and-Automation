"""T_Sensing_CCR_GUI: a dead LS350 is tried again until Stop, at growing intervals."""
from unittest.mock import MagicMock

import pytest

import pica.lakeshore.T_Sensing_CCR_GUI as M


@pytest.fixture
def gui():
    g = object.__new__(M.CCRTempMonitorGUI)
    g.start_time, g.poll_count, g.ls350_misses = 0.0, 0, 0
    g.params = {"input": "A", "delay": 1.0}
    g.lbl_elapsed, g.lbl_status = MagicMock(), MagicMock()
    g.lbl_status.cget.side_effect = lambda key: {"text": "LOGGING", "bg": "blue"}[key]
    g.ls350, g.ls340 = MagicMock(timeout_ms=5000), MagicMock()
    g.ls350.get_temperature.side_effect = IOError("VI_ERROR_TMO")
    g.stop_monitoring, g._beep = MagicMock(), MagicMock()
    g.delays, g.lines = [], []
    g._schedule_poll, g.log = g.delays.append, g.lines.append
    return g


def test_dead_ls350_never_ends_the_log(gui):
    for _ in range(10):
        gui._logging_tick()
    assert gui.delays == [1000, 1000, 1000, 2000, 5000, 10000, 30000, 60000, 60000, 60000]
    assert not gui.stop_monitoring.called and not gui.ls350.close.called
    assert gui._beep.call_count == 1
    assert gui.ls350._set_timeout.call_args[0] == (2000,)


def test_the_answer_restores_timeout_and_banner(gui):
    for _ in range(4):
        gui._logging_tick()
    gui._ls350_is_back()
    assert gui.ls350._set_timeout.call_args[0] == (5000,)
    gui.lbl_status.config.assert_called_with(text="LOGGING", bg="blue")
