"""Focused tests for the RDGST? == 0 end-of-ramp guard in the L350 Delta R-T GUI."""
import time
from unittest.mock import MagicMock

import pytest

from pica.keithley.delta_mode.Delta_RT_K6221_K2182_L350_T_Control_GUI import (
    Active_Delta_Backend,
    Advanced_Delta_GUI,
)


def _make_gui(temp, status, end_temp=300.0, cutoff=350.0):
    gui = Advanced_Delta_GUI.__new__(Advanced_Delta_GUI)
    gui.root = MagicMock()
    gui.log = MagicMock()
    gui.stop_measurement = MagicMock()
    gui.is_running = True
    gui.start_time = time.time()
    gui.current_heater_range = 'high'
    gui.data_file_handle = None
    gui._plot_dirty = False
    gui.data_storage = {
        'time': [],
        'temperature': [],
        'voltage': [],
        'resistance': [],
    }
    gui.params = {
        'current': 1e-3,
        'end_temp': end_temp,
        'cutoff': cutoff,
    }
    gui.backend = MagicMock()
    gui.backend.get_temperature.return_value = temp
    gui.backend.get_reading_status.return_value = status
    gui.backend.get_heater_status.return_value = (0, "No error")
    gui.backend.get_heater_output.return_value = 10.0
    gui.backend.get_delta_measurement.return_value = 0.02
    return gui


@pytest.mark.parametrize("raw,expected", [("000\n", 0), ("032", 32), ("1", 1)])
def test_backend_get_reading_status_queries_rdgst_a(raw, expected):
    backend = Active_Delta_Backend.__new__(Active_Delta_Backend)
    backend.lakeshore = MagicMock()
    backend.lakeshore.query.return_value = raw

    assert backend.get_reading_status() == expected
    backend.lakeshore.query.assert_called_once_with('RDGST? A')


def test_backend_get_reading_status_returns_zero_when_disconnected():
    backend = Active_Delta_Backend.__new__(Active_Delta_Backend)
    backend.lakeshore = None

    assert backend.get_reading_status() == 0


def test_nonzero_rdgst_does_not_end_ramp_at_end_temp():
    gui = _make_gui(temp=305.0, status=32, end_temp=300.0, cutoff=350.0)

    gui._update_measurement_loop()

    gui.stop_measurement.assert_not_called()
    gui.root.after.assert_called_once_with(900, gui._update_measurement_loop)
    assert gui.data_storage['temperature'] == [305.0]
    assert gui.data_storage['voltage'] == [0.02]
    assert gui.data_storage['resistance'] == [20.0]
    assert any("RDGST? A = 32" in call.args[0] for call in gui.log.call_args_list)


def test_zero_rdgst_ends_ramp_at_end_temp():
    gui = _make_gui(temp=305.0, status=0, end_temp=300.0, cutoff=350.0)

    gui._update_measurement_loop()

    gui.stop_measurement.assert_called_once_with()
    gui.root.after.assert_not_called()
    assert any("Target temperature reached" in call.args[0] for call in gui.log.call_args_list)


def test_cutoff_still_stops_on_nonzero_rdgst():
    gui = _make_gui(temp=355.0, status=32, end_temp=300.0, cutoff=350.0)

    gui._update_measurement_loop()

    gui.stop_measurement.assert_called_once_with()
    gui.root.after.assert_not_called()
    assert any("SAFETY CUTOFF REACHED" in call.args[0] for call in gui.log.call_args_list)
