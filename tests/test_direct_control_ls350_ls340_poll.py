"""Direct Control LS350 / LS340: live polling when the instrument goes silent.

Polling runs on the window's own thread. Until 23 Dec 2026 every query of a pass
waited for its own timeout, so a pulled cable froze the window for about a
minute at a time. Now one more question is asked, and polling stops with a note.
"""
import importlib
from unittest.mock import MagicMock

import pytest


class Timeout(Exception):
    pass


class Bus:
    def __init__(self):
        self.asked, self.sent, self.dead, self.refused = [], [], False, ()
        self.replies = {}

    def query(self, command):
        self.asked.append(command)
        if self.dead or command.startswith(self.refused or "\0"):
            raise Timeout("VI_ERROR_TMO")
        return "1" if command.startswith("KRDG?") else "1,1,1,1,1,1"

    def write(self, command):
        self.sent.append(command)

    def clear(self):
        if self.dead:
            raise Timeout("VI_ERROR_TMO")


@pytest.fixture(params=["L350", "L340"])
def gui(request, monkeypatch):
    mod = importlib.import_module(
        f"pica.lakeshore.T_Control_{request.param}_DirectControl_GUI")
    monkeypatch.setattr(mod, "pyvisa", MagicMock(VisaIOError=Timeout))
    app = object.__new__(mod.DirectControlGUI)
    cls = getattr(mod, f"Lakeshore{request.param[1:]}Backend")
    app.backend = object.__new__(cls)
    app.backend.lakeshore = app.bus = Bus()
    app.root, app.poll_btn, app.poll_cd_var = MagicMock(), MagicMock(), MagicMock()
    app.status_labels = MagicMock()
    app.is_connected = app.polling_active = True
    app.lines = []
    app.log = app.lines.append
    return app


def test_a_dead_instrument_stops_polling_after_two_questions(gui):
    gui.bus.dead = True
    gui._poll_loop()
    assert len(gui.bus.asked) == 2, gui.bus.asked
    assert gui.polling_active is False and not gui.root.after.called
    assert any("polling stopped: the instrument did not answer" in x for x in gui.lines)
    assert gui.bus.sent == []                      # heater left alone
    assert gui.is_connected is True


def test_one_refused_query_does_not_stop_polling(gui):
    gui.bus.refused = "PID?"
    gui._poll_loop()
    assert gui.polling_active is True and gui.root.after.called
    assert sum(q.startswith("PID?") for q in gui.bus.asked) == 2
