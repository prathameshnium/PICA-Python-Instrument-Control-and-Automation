"""The two LS340 T-scans may say "Heater OFF" only when RANGE? read back 0.

    pica/keysight/Temprature_Scan_L340_E4980A_GUI.py
    pica/novocontrol/Temprature_Scan_L340_AlphaAN_GUI.py

Until 23 Dec 2026 a failed heater-off was printed to the Python console only,
while the window showed "Heater OFF". The LS350 versions already checked it.
"""
import importlib
from unittest.mock import MagicMock

import pytest

MODULES = ("pica.keysight.Temprature_Scan_L340_E4980A_GUI",
           "pica.novocontrol.Temprature_Scan_L340_AlphaAN_GUI")


class Bus:
    """An LS340 whose heater range can be stuck, or which is off the bus."""

    def __init__(self, stuck=False, dead=False):
        self.stuck, self.dead, self.range = stuck, dead, 5

    def write(self, command):
        if self.dead:
            raise IOError("VI_ERROR_TMO")
        if command.startswith("RANGE ") and not self.stuck:
            self.range = int(command.split()[1])

    def query(self, command):
        if self.dead:
            raise IOError("VI_ERROR_TMO")
        return str(self.range) if command.startswith("RANGE?") else "0"

    def close(self):
        pass


@pytest.fixture(params=MODULES)
def gui(request, monkeypatch):
    mod = importlib.import_module(request.param)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    box = MagicMock()
    monkeypatch.setattr(mod, "messagebox", box)
    app = object.__new__(mod.Integrated_CT_GUI)
    app.banners = []
    app._banner = lambda message, beep=False: app.banners.append(message)
    app.log = lambda _message: None
    for name in ("start_button", "scan_button", "root", "data_queue",
                 "_set_run_inputs_state", "_drain_queue_at_stop",
                 "_update_live_plots"):
        setattr(app, name, MagicMock())
    app._close_after_stop = False
    app.is_running = True
    app.dialogs = box
    ls = object.__new__(mod.Lakeshore340_Backend)
    backend = object.__new__(mod.Combined_Backend)
    backend.lakeshore, backend.lcr = ls, MagicMock()
    backend.kill_heater_confirmed = None
    backend.last_heater_off_confirmed = None
    app.backend = backend
    # Worker already finished: Stop closes the instruments straight away.
    app.stop_measurement = lambda from_user=True: app._finalize_stop(from_user)

    def end(how, bus):
        ls.instrument = bus
        {"stop": lambda: app.stop_measurement(True),
         "complete": app._handle_complete_event,
         "cutoff": app._handle_cutoff_event,
         "error": lambda: app._handle_runtime_error(RuntimeError("x")),
         }[how]()
        return app.banners

    app.end = end
    return app


ENDINGS = ("stop", "complete", "cutoff", "error")


@pytest.mark.parametrize("how", ENDINGS)
@pytest.mark.parametrize("bus", ({"stuck": True}, {"dead": True}))
def test_a_failed_heater_off_is_never_called_off(gui, how, bus):
    banners = gui.end(how, Bus(**bus))
    assert "HEATER OFF NOT CONFIRMED" in banners[-1], banners
    assert not any("Heater OFF" in text for text in banners), banners
    gui.backend.lcr.close_instrument.assert_called_once()


@pytest.mark.parametrize("how", ENDINGS)
def test_a_confirmed_heater_off_is_reported_as_before(gui, how):
    bus = Bus()
    banners = gui.end(how, bus)
    assert bus.range == 0
    assert "Heater OFF (RAMP 1,0,0 + RANGE 0)" in banners[-1], banners
    assert not any("CRITICAL" in text for text in banners), banners
    gui.dialogs.showwarning.assert_not_called()


@pytest.mark.parametrize("stuck, wanted", ((True, "NOT CONFIRMED"),
                                           (False, "Heater OFF")))
def test_the_result_follows_when_the_worker_finishes_late(gui, stuck, wanted):
    gui.stop_measurement = lambda from_user=True: None
    banners = gui.end("complete", Bus(stuck=stuck))
    assert "Turning the heater off" in banners[-1]
    gui._finalize_stop(False)
    assert banners[-1].count("Measurement complete.") == 1
    assert wanted in banners[-1], banners


def test_closing_the_window_with_the_heater_on_warns_first(gui):
    gui._close_after_stop = True
    gui.end("stop", Bus(dead=True))
    gui.dialogs.showwarning.assert_called_once()
    gui.root.destroy.assert_called_once()
