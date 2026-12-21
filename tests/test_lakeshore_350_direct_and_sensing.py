"""Unit tests for LS-1 and LS-2 fixes on Lake Shore Model 350 modules.

Covers:
  - pica.lakeshore.T_Sensing_L350_GUI.Lakeshore350_Backend.configure_for_monitoring
  - pica.lakeshore.T_Control_L350_DirectControl_GUI.Lakeshore350Backend
    (set_output_mode, set_display_single, set_display_dual)
  - pica.lakeshore.T_Control_L350_DirectControl_GUI input config handlers
    (_read_input_config, _send_input_config)
"""
import os
import sys
from unittest.mock import patch

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pica.lakeshore import T_Sensing_L350_GUI as sensing_mod
from pica.lakeshore import T_Control_L350_DirectControl_GUI as direct_mod


class FakeVisaResource:
    """Minimal fake VISA resource recording writes and answering queries."""

    def __init__(self, responses=None):
        self.writes = []
        self.queries = []
        self.responses = dict(responses or {})

    def write(self, cmd):
        self.writes.append(cmd)

    def query(self, cmd):
        self.queries.append(cmd)
        resp = self.responses[cmd]
        if isinstance(resp, Exception):
            raise resp
        return resp


class FakeVar:
    """Tk StringVar stand-in for headless GUI handler tests."""

    def __init__(self, value=''):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


def _make_sensing_backend(instrument):
    backend = sensing_mod.Lakeshore350_Backend.__new__(
        sensing_mod.Lakeshore350_Backend)
    backend.instrument = instrument
    return backend


def _make_direct_backend(instrument):
    backend = direct_mod.Lakeshore350Backend.__new__(
        direct_mod.Lakeshore350Backend)
    backend.lakeshore = instrument
    backend.rm = None
    return backend


def _make_input_gui(backend, channel='A', sensor='NTC RTD (Cernox/Rox)',
                    comp='Off'):
    gui_cls = direct_mod.DirectControlGUI
    gui = gui_cls.__new__(gui_cls)
    gui.backend = backend
    gui.intype_ch_var = FakeVar(channel)
    gui.intype_sensor_var = FakeVar(sensor)
    gui.intype_comp_var = FakeVar(comp)
    gui.logs = []
    gui.log = gui.logs.append
    gui._require_connection = lambda: backend.is_connected
    return gui


# ---------------------------------------------------------------------------
# LS-1: T_Sensing_L350_GUI passive monitoring must never send *RST
# ---------------------------------------------------------------------------

def test_sensing_configure_for_monitoring_sends_only_cls():
    inst = FakeVisaResource()
    backend = _make_sensing_backend(inst)

    with patch.object(sensing_mod.time, 'sleep'):
        backend.configure_for_monitoring()

    assert inst.writes == ['*CLS']
    assert '*RST' not in inst.writes
    assert not any(cmd.upper().startswith('RANGE') for cmd in inst.writes)


# ---------------------------------------------------------------------------
# LS-2a: OUTMODE uses 4 fields with integer input code 0..4
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('channel,expected_code', [
    ('None', 0),
    ('NONE', 0),
    ('A', 1),
    ('b', 2),
    ('C', 3),
    ('D', 4),
    (0, 0),
    (1, 1),
    (2, 2),
    (3, 3),
    (4, 4),
])
def test_set_output_mode_four_fields_with_integer_input(channel, expected_code):
    inst = FakeVisaResource()
    backend = _make_direct_backend(inst)

    returned = backend.set_output_mode(1, 2, channel, powerup=1)

    expected = f'OUTMODE 1,2,{expected_code},1'
    assert returned == expected
    assert inst.writes == [expected]
    assert len(expected.split(',')) == 4


def test_set_output_mode_default_args():
    inst = FakeVisaResource()
    backend = _make_direct_backend(inst)

    returned = backend.set_output_mode(2, 1)

    assert returned == 'OUTMODE 2,1,1,0'
    assert inst.writes == ['OUTMODE 2,1,1,0']


def test_set_output_mode_rejects_removed_extra_args():
    inst = FakeVisaResource()
    backend = _make_direct_backend(inst)

    with pytest.raises(TypeError):
        backend.set_output_mode(1, 1, 'A', 0, polarity=1)
    with pytest.raises(TypeError):
        backend.set_output_mode(1, 1, 'A', 0, filter_on=1)
    with pytest.raises(TypeError):
        backend.set_output_mode(1, 1, 'A', 0, delay=5)


@pytest.mark.parametrize('bad_channel', ['Z', 'E', -1, 5, True])
def test_set_output_mode_rejects_invalid_channel(bad_channel):
    inst = FakeVisaResource()
    backend = _make_direct_backend(inst)

    with pytest.raises(ValueError):
        backend.set_output_mode(1, 1, bad_channel)
    assert inst.writes == []


# ---------------------------------------------------------------------------
# LS-2b: DISPLAY 4,0,1 and DISPFLD with integer input codes (never DFLD)
# ---------------------------------------------------------------------------

def test_set_display_single_uses_custom_mode_and_dispfld():
    inst = FakeVisaResource()
    backend = _make_direct_backend(inst)

    returned = backend.set_display_single('B', units=2)

    assert inst.writes == [
        'DISPLAY 4,0,1',
        'DISPFLD 1,2,2',
    ]
    assert returned == 'DISPLAY 4,0,1; DISPFLD 1,2,2'
    assert not any('DFLD ' in cmd for cmd in inst.writes)


def test_set_display_dual_uses_custom_mode_and_dispfld():
    inst = FakeVisaResource()
    backend = _make_direct_backend(inst)

    returned = backend.set_display_dual('A', 'C', units1=1, units2=3)

    assert inst.writes == [
        'DISPLAY 4,0,1',
        'DISPFLD 1,1,1',
        'DISPFLD 2,3,3',
    ]
    assert returned == 'DISPLAY 4,0,1; DISPFLD 1,1,1; DISPFLD 2,3,3'
    assert not any('DFLD ' in cmd for cmd in inst.writes)


# ---------------------------------------------------------------------------
# LS-2c: INTYPE? index 3 is compensation; _send_input_config read-modify-write
# ---------------------------------------------------------------------------

def test_read_input_config_uses_index_3_compensation_not_index_4_units():
    # sensor=3 (NTC RTD), autorange=1, range=5, compensation=0, units=1 (K)
    # Old buggy code read parts[4] (=1) and wrongly reported compensation='On'.
    inst = FakeVisaResource({'INTYPE? A': '3,1,5,0,1\n'})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(backend, channel='A', comp='On')

    gui._read_input_config()

    assert gui.intype_sensor_var.get() == 'NTC RTD (Cernox/Rox)'
    assert gui.intype_comp_var.get() == 'Off'


def test_read_input_config_reads_four_field_reply_with_comp_on():
    # sensor=2 (PT RTD), autorange=1, range=3, compensation=1
    inst = FakeVisaResource({'INTYPE? B': '2,1,3,1'})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(backend, channel='B', comp='Off')

    gui._read_input_config()

    assert gui.intype_sensor_var.get() == 'Platinum RTD'
    assert gui.intype_comp_var.get() == 'On'


def test_send_input_config_preserves_autorange_range_units_and_excitation():
    inst = FakeVisaResource({'INTYPE? A': '3,1,4,0,2,1'})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(
        backend, channel='A', sensor='NTC RTD (Cernox/Rox)', comp='On')

    gui._send_input_config()

    assert inst.queries == ['INTYPE? A']
    assert inst.writes == ['INTYPE A,3,1,4,1,2,1']


def test_send_input_config_preserves_five_field_reply():
    inst = FakeVisaResource({'INTYPE? B': '2,0,3,1,3'})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(
        backend, channel='B', sensor='Platinum RTD', comp='Off')

    gui._send_input_config()

    assert inst.queries == ['INTYPE? B']
    assert inst.writes == ['INTYPE B,2,0,3,0,3,0']


def test_send_input_config_uses_safe_rtd_default_when_read_fails():
    inst = FakeVisaResource({'INTYPE? C': OSError('VI_ERROR_TMO')})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(
        backend, channel='C', sensor='NTC RTD (Cernox/Rox)', comp='On')

    gui._send_input_config()

    assert inst.queries == ['INTYPE? C']
    assert inst.writes == ['INTYPE C,3,1,0,1,1,0']
    assert any('WARNING' in line for line in gui.logs)


def test_send_input_config_sensor_change_resets_range_safely_preserves_units():
    # Changing from NTC RTD (3) with range=8, units=2, exc=1 to Si Diode (1)
    inst = FakeVisaResource({'INTYPE? A': '3,1,8,1,2,1'})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(
        backend, channel='A', sensor='Silicon Diode', comp='Off')

    gui._send_input_config()

    assert inst.writes == ['INTYPE A,1,0,0,0,2,0']


def test_send_input_config_sensor_change_to_rtd_enables_autorange():
    # Changing from Silicon Diode (1) with autorange=0, range=1, units=1 to PT RTD (2)
    inst = FakeVisaResource({'INTYPE? D': '1,0,1,0,1,0'})
    backend = _make_direct_backend(inst)
    gui = _make_input_gui(
        backend, channel='D', sensor='Platinum RTD', comp='On')

    gui._send_input_config()

    assert inst.writes == ['INTYPE D,2,1,0,1,1,0']
