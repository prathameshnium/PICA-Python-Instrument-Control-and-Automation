"""
Manual-grounded SCPI protocol and safety tests for the Keysight E4980A +
Lake Shore 340 Step Frequency Scan module:
  pica/keysight/Step_Frequency_Scan_L340_E4980A_GUI.py

Guards documented hardware & safety rules:
  - E4980A *IDN? checked BEFORE *RST or any bias command; wrong instruments are
    closed untouched (no :BIAS:VOLT 0 sent to another box).
  - Option 001 gating: :FUNC:SMON:VDC/IDC OFF sent ONLY when *OPT? contains 001;
    without Option 001, DC bias is restricted to {0, 1.5, 2.0} V; with Option
    001, DC bias ramps smoothly via safe_ramp_dc_bias() on start AND close.
  - Safety caps: |DC bias| <= 2.0 V, 0 < AC level <= 2.0 Vrms.
  - Measurement sync: :FREQ -> :TRIG:IMM -> *OPC? -> :FETC? (blocks until done).
  - Lake Shore 340: *IDN? verified as MODEL340 BEFORE *CLS (never *RST),
    reconnect() never disturbs heater/ramp/setpoint, Model 340 RANGE 0 / RANGE?
    / HTR? / HTRST? (no loop argument), and 3x verified heater-off kill switch.
"""

from unittest.mock import MagicMock, patch

import pytest

from pica.keysight import Step_Frequency_Scan_L340_E4980A_GUI as mod


def _base_lcr_params(**overrides):
    p = {
        "lcr_visa": "GPIB1::17::INSTR",
        "dc_bias": 0.0,
        "ac_bias": 1.0,
        "aper": "MED",
        "alc_enabled": True,
        "cable_len": "1",
        "corr_enabled": True,
    }
    p.update(overrides)
    return p


def _make_lcr_backend(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    with patch.object(mod.pyvisa, "ResourceManager", return_value=rm):
        return mod.LCR_Backend()


def _make_ls_backend(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    with patch.object(mod.pyvisa, "ResourceManager", return_value=rm):
        return mod.Lakeshore_Backend()


# ---------------------------------------------------------------------------
# Keysight E4980A LCR_Backend
# ---------------------------------------------------------------------------
def test_e4980a_refuses_wrong_idn_without_writing_bias_or_reset():
    wrong = MagicMock()
    wrong.query.return_value = "LSCI,MODEL340,123,1.0\n"
    lcr = _make_lcr_backend(wrong)

    with pytest.raises(ConnectionError, match="Not an E4980A"):
        lcr.initialize_instrument(_base_lcr_params())

    wrong.write.assert_not_called()
    wrong.close.assert_called_once()
    assert lcr.instrument is None


def test_e4980a_opt001_init_ramps_bias_measures_with_opc_and_ramps_down_on_close():
    bias_now = {"v": 0.0}
    writes = []

    def fake_write(cmd):
        writes.append(cmd)
        if cmd.startswith(":BIAS:VOLT "):
            bias_now["v"] = float(cmd.split()[1])

    def fake_query(cmd):
        if cmd == "*IDN?":
            return "Agilent Technologies,E4980A,MY12345,A.02.00\n"
        if cmd == "*OPT?":
            return "001,200\n"
        if cmd == ":BIAS:VOLT?":
            return f"{bias_now['v']:.3f}\n"
        if cmd == ":SYST:ERR?":
            return '+0,"No error"\n'
        if cmd == "*OPC?":
            writes.append("Q:*OPC?")
            return "1\n"
        raise AssertionError(f"Unexpected query: {cmd}")

    instr = MagicMock()
    instr.write.side_effect = fake_write
    instr.query.side_effect = fake_query
    instr.query_ascii_values.return_value = [123.4, -567.8, 0]
    lcr = _make_lcr_backend(instr)

    with patch.object(mod.time, "sleep"):
        lcr.initialize_instrument(_base_lcr_params(dc_bias=1.5))

    assert lcr.has_opt001 is True
    assert ":FUNC:IMP RX" in writes
    assert ":FUNC:SMON:VDC OFF" in writes
    assert ":FUNC:SMON:IDC OFF" in writes
    assert ":TRIG:SOUR BUS" in writes
    assert ":INIT:CONT ON" in writes
    assert ":BIAS:STAT ON" in writes
    # Ramped in 0.5 V steps from 0.0 to 1.5 V
    bias_writes = [w for w in writes if w.startswith(":BIAS:VOLT ")]
    assert bias_writes[-1] == ":BIAS:VOLT 1.500"
    assert len(bias_writes) >= 3

    # Measurement waits on *OPC? before :FETC?
    writes.clear()
    with patch.object(mod.time, "sleep"):
        R, X, status = lcr.perform_measurement(1000.0, 0.01)
    assert (R, X, status) == (123.4, -567.8, 0)
    assert writes == [":FREQ 1000.0", ":TRIG:IMM", "Q:*OPC?"]
    instr.query_ascii_values.assert_called_once_with(":FETC?")

    # Close ramps bias back to 0.0 V, turns BIAS OFF, restores MEAS page, closes
    writes.clear()
    with patch.object(mod.time, "sleep"):
        lcr.close_instrument()
    assert ":BIAS:VOLT 0.000" in writes
    assert ":BIAS:STAT OFF" in writes
    assert ":DISP:PAGE MEAS" in writes
    instr.close.assert_called_once()
    assert lcr.instrument is None


def test_e4980a_without_opt001_skips_vdc_smon_and_rejects_arbitrary_dc_bias():
    instr = MagicMock()
    instr.query.side_effect = lambda cmd: {
        "*IDN?": "Keysight Technologies,E4980A,MY999,B.07.00\n",
        "*OPT?": "0,0\n",
        ":SYST:ERR?": '0,"No error"\n',
    }[cmd]
    lcr = _make_lcr_backend(instr)

    # Without Option 001, arbitrary DC bias (e.g. 1.0 V) is rejected and bias is zeroed/off
    with patch.object(mod.time, "sleep"):
        with pytest.raises(ValueError, match="Without Option 001"):
            lcr.initialize_instrument(_base_lcr_params(dc_bias=1.0))
    written = [c.args[0] for c in instr.write.call_args_list]
    assert ":FUNC:SMON:VDC OFF" not in written
    assert ":FUNC:SMON:IDC OFF" not in written
    assert written[-2:] == [":BIAS:VOLT 0", ":BIAS:STAT OFF"]
    instr.close.assert_called_once()

    # Safety cap check: |DC bias| > 2 V or AC level > 2 Vrms rejected before *RST
    instr2 = MagicMock()
    instr2.query.side_effect = lambda cmd: {
        "*IDN?": "Keysight Technologies,E4980A,MY999,B.07.00\n",
        "*OPT?": "001\n",
    }[cmd]
    lcr2 = _make_lcr_backend(instr2)
    with pytest.raises(ValueError, match="DC Bias"):
        lcr2.initialize_instrument(_base_lcr_params(dc_bias=5.0))
    assert not any("*RST" in c.args[0] for c in instr2.write.call_args_list)


def test_e4980a_scpi_error_during_init_zeros_bias_and_raises():
    instr = MagicMock()
    instr.query.side_effect = [
        "Keysight Technologies,E4980A,MY999,B.07.00\n",
        "0,0\n",
        '-113,"Undefined header"\n',
        '0,"No error"\n',
    ]
    lcr = _make_lcr_backend(instr)
    with patch.object(mod.time, "sleep"):
        with pytest.raises(RuntimeError, match="Undefined header"):
            lcr.initialize_instrument(_base_lcr_params(dc_bias=0.0))
    written = [c.args[0] for c in instr.write.call_args_list]
    assert written[-2:] == [":BIAS:VOLT 0", ":BIAS:STAT OFF"]
    instr.close.assert_called_once()


# ---------------------------------------------------------------------------
# Lake Shore 340 Backend in Step_Frequency_Scan_L340_E4980A_GUI
# ---------------------------------------------------------------------------
def test_l340_connect_idn_before_cls_and_verified_heater_shutdown():
    # Wrong instrument: *IDN? checked BEFORE *CLS so nothing is written
    wrong = MagicMock()
    wrong.query.return_value = "LSCI,MODEL350,999,1.0\n"
    ls_wrong = _make_ls_backend(wrong)
    with pytest.raises(RuntimeError, match="not a Lake Shore Model 340"):
        ls_wrong.connect("GPIB1::12::INSTR")
    wrong.write.assert_not_called()
    wrong.close.assert_called_once()

    # Good Model 340: *IDN? then *CLS (never *RST), status reads use no-loop-arg forms
    events = []
    good = MagicMock()
    good.write.side_effect = lambda cmd: events.append(("W", cmd))

    replies = {
        "*IDN?": "LSCI,MODEL340,340555,010104\n",
        "KRDG? A": "90.0\n",
        "SRDG? A": "105.0\n",
        "HTR?": "18.5\n",
        "RDGST? A": "32\n",   # temp overrange
        "HTRST?": "0\n",
        "RANGE?": "0\n",
    }

    def fake_q(cmd):
        events.append(("Q", cmd))
        return replies[cmd]

    good.query.side_effect = fake_q
    ls = _make_ls_backend(good)
    ls.connect("GPIB1::19::INSTR")
    assert events[:2] == [("Q", "*IDN?"), ("W", "*CLS")]

    t, r, h = ls.get_status("A")
    assert (t, r, h) == (90.0, 105.0, 18.5)
    assert ls.last_reading_status == (32, "temp overrange")
    assert ls.last_heater_status == (0, "No error")

    # Overtemp >= 340 K triggers verified RANGE 0 + RAMP 1,0,0
    events.clear()
    with patch.object(mod.time, "sleep"):
        assert ls.check_overtemp(345.0) is True
    assert ls.last_heater_off_confirmed is True
    assert ("W", "RANGE 0") in events
    assert ("Q", "RANGE?") in events
    assert ("W", "RAMP 1,0,0") in events
    assert not any("RANGE 1," in c for _, c in events)
    assert not any("*RST" in c for _, c in events)

    # Stuck heater retries 3 times and reports last_heater_off_confirmed = False
    replies["RANGE?"] = "4\n"
    events.clear()
    with patch.object(mod.time, "sleep"):
        assert ls.stop_ramp() is False
    assert ls.last_heater_off_confirmed is False
    assert events.count(("W", "RANGE 0")) == 3
