"""
Manual-grounded SCPI protocol, math, and safety tests for the AC R-T
(Keithley 6221 + SR830 + Lake Shore 340 Passive Sensing) module:
  pica/lockin/sr830/RT_AC_K6221_SR830_L340_T_Sensing_GUI.py

Guards documented instrument rules from:
  - Stanford Research SR830 Manual ch. 5 (OUTX 1 before queries, FMOD 0 / RSLP 1
    external TTL reference, atomic SNAP? 1,2,3,4, IFC serial-poll wait)
  - Keithley 6220/6221 Reference Manual sec. 7 (peak vs RMS sqrt(2) factor,
    range/compliance limits, abort->freq->ampl->arm->init->OUTP? order, safe
    SOUR:WAVE:ABOR + OUTP OFF shutdown)
  - Lake Shore Model 340 Manual ch. 9 (strict MODEL340 *IDN? check, *CLS only
    never *RST, RANGE 0 without loop arg + RANGE? verification, never touch
    heater at stop, RDGST? bit decoding)
"""

import math
from unittest.mock import MagicMock, patch

import pytest

from pica.lockin.sr830 import RT_AC_K6221_SR830_L340_T_Sensing_GUI as mod


def _mock_rm_returning(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    return rm


# ---------------------------------------------------------------------------
# SR830 Lock-In protocol (SR830 Manual ch. 5)
# ---------------------------------------------------------------------------
def test_sr830_sends_outx1_before_idn_and_refuses_wrong_instrument():
    # Good SR830: OUTX 1 must be written before *IDN? is queried
    events = []
    instr = MagicMock()
    instr.write.side_effect = lambda cmd: events.append(("W", cmd))

    def fake_query(cmd):
        events.append(("Q", cmd))
        return "Stanford_Research_Systems,SR830,s/n12345,ver1.07\n"

    instr.query.side_effect = fake_query
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(instr)):
        lockin = mod.SR830Lockin("GPIB1::8::INSTR")

    assert events[:2] == [("W", "OUTX 1"), ("Q", "*IDN?")]
    assert "SR830" in lockin.idn

    # Wrong instrument at that address -> rejected and closed cleanly
    wrong = MagicMock()
    wrong.query.return_value = "KEITHLEY INSTRUMENTS INC.,MODEL 6221,123,1.0\n"
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(wrong)):
        with pytest.raises(ConnectionError, match="not an SR830"):
            mod.SR830Lockin("GPIB1::8::INSTR")
    wrong.close.assert_called_once()


def test_sr830_external_reference_commands_and_input_validation():
    instr = MagicMock()
    instr.query.return_value = "Stanford_Research_Systems,SR830,s/n1,v1\n"
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(instr)):
        lockin = mod.SR830Lockin("GPIB1::8::INSTR")
    instr.write.reset_mock()

    # Rejects current input modes (ISRC 2/3) and booleans before writing anything
    with pytest.raises(ValueError, match="voltage input"):
        lockin.configure_for_external_reference(1, 0.0, 2, 0, 0, 0, 0, 18, 8, 2, 1)
    with pytest.raises(ValueError, match="voltage input"):
        lockin.configure_for_external_reference(1, 0.0, True, 0, 0, 0, 0, 18, 8, 2, 1)
    with pytest.raises(ValueError, match="Harmonic"):
        lockin.configure_for_external_reference(0, 0.0, 1, 0, 0, 0, 0, 18, 8, 2, 1)
    with pytest.raises(ValueError, match="Phase"):
        lockin.configure_for_external_reference(1, 999.0, 1, 0, 0, 0, 0, 18, 8, 2, 1)
    instr.write.assert_not_called()

    # Valid call emits exact external-reference TTL rising-edge sequence
    lockin.configure_for_external_reference(
        harmonic=1, phase=0.0, isrc=1, icpl=0, ignd=0, ilin=3,
        sync=1, sens=18, oflt=8, ofsl=2, rmod=1,
    )
    written = [c.args[0] for c in instr.write.call_args_list]
    assert written[:4] == ["FMOD 0", "RSLP 1", "HARM 1", "PHAS 0.00"]
    assert "ISRC 1" in written
    assert "OFLT 8" in written
    assert "SENS 18" in written


def test_sr830_atomic_snap_and_auto_gain_ifc_poll():
    instr = MagicMock()
    replies = {
        "*IDN?": "Stanford_Research_Systems,SR830,s/n1,v1\n",
        "SNAP? 1,2,3,4": "1.25E-3,-2.5E-4,1.27475E-3,-11.31\n",
        "SENS?": "19\n",
        "PHAS?": "12.50\n",
        "LIAS?": "0\n",
        "FREQ?": "17.300\n",
    }
    instr.query.side_effect = lambda cmd: replies[cmd]
    # First poll: busy (bit 1 = 0), second poll: VISA timeout, third poll: IFC bit set (2)
    instr.read_stb.side_effect = [0, TimeoutError("VI_ERROR_TMO"), 1 << mod.STB_IFC_BIT]

    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(instr)), \
         patch.object(mod.time, "sleep"):
        lockin = mod.SR830Lockin("GPIB1::8::INSTR")
        x, y, r, theta = lockin.snap()
        assert (x, y, r, theta) == pytest.approx((1.25e-3, -2.5e-4, 1.27475e-3, -11.31))
        assert lockin.read_reference_frequency() == pytest.approx(17.3)
        assert lockin.read_lia_status() == 0

        new_sens = lockin.auto_gain(wait=True, timeout_s=5.0, poll_s=0.0)
        assert new_sens == 19
        assert lockin.last_auto_timed_out is False

        # Stop check cancels auto_phase immediately without reading PHAS?
        instr.read_stb.side_effect = [0]
        assert lockin.auto_phase(wait=True, timeout_s=5.0, poll_s=0.0, stop_check=lambda: True) is None


# ---------------------------------------------------------------------------
# Keithley 6221 Wave Source protocol & peak/RMS math (6221 Manual sec. 7)
# ---------------------------------------------------------------------------
def test_k6221_peak_rms_conversion_and_drive_validation():
    i_peak = 1.0e-3
    i_rms = mod.rms_from_peak(i_peak)
    assert i_rms == pytest.approx(i_peak / math.sqrt(2.0))
    assert mod.peak_from_rms(i_rms) == pytest.approx(i_peak)

    # Valid drive passes
    mod.validate_drive(frequency_hz=17.3, current_peak_a=1e-4, compliance_v=10.0)

    # Out-of-range frequency, amplitude, compliance rejected before any bus write
    with pytest.raises(ValueError, match="Frequency"):
        mod.validate_drive(0.0001, 1e-4, 10.0)
    with pytest.raises(ValueError, match="wave range|limit"):
        mod.validate_drive(mod.DETECTOR_FREQ_MAX + 1.0, 1e-4, 10.0)
    with pytest.raises(ValueError, match="Current amplitude"):
        mod.validate_drive(17.3, 0.2, 10.0)
    with pytest.raises(ValueError, match="Compliance"):
        mod.validate_drive(17.3, 1e-4, 150.0)


def test_k6221_prepare_set_drive_order_and_safe_shutdown():
    instr = MagicMock()
    instr.query.side_effect = lambda cmd: {
        "*IDN?": "KEITHLEY INSTRUMENTS INC.,MODEL 6221,12345,D03\n",
        "OUTP?": "0\n",
        "SYST:ERR?": '0,"No error"\n',
    }[cmd]

    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(instr)), \
         patch.object(mod.time, "sleep"):
        src = mod.K6221WaveSource("GPIB1::13::INSTR")
        src.prepare(compliance_v=10.0, phase_marker=True, pmark_line=3, pmark_phase=0.0)
        prep_cmds = [c.args[0] for c in instr.write.call_args_list]
        assert "SOUR:CURR:COMP 10.0000" in prep_cmds
        assert "SOUR:WAVE:FUNC SIN" in prep_cmds
        assert "SOUR:WAVE:OFFS 0" in prep_cmds
        assert "SOUR:WAVE:RANG BEST" in prep_cmds
        assert "SOUR:WAVE:DUR:TIME INF" in prep_cmds
        assert "SOUR:WAVE:PMAR:STAT ON" in prep_cmds
        assert "SOUR:WAVE:PMAR:OLIN 3" in prep_cmds

        instr.write.reset_mock()
        src.set_drive(frequency_hz=17.3, current_peak_a=1e-4)
        drive_cmds = [c.args[0] for c in instr.write.call_args_list]
        # 6221 manual note 12-13 order: ABOR -> FREQ -> AMPL -> ARM -> INIT -> OUTP ON
        assert drive_cmds[0] == "SOUR:WAVE:ABOR"
        assert drive_cmds[1].startswith("SOUR:WAVE:FREQ 17.3")
        assert drive_cmds[2].startswith("SOUR:WAVE:AMPL ")
        assert drive_cmds[3:5] == ["SOUR:WAVE:ARM", "SOUR:WAVE:INIT"]
        assert drive_cmds[-1] == "OUTP ON"

        assert src.read_error() == (0, "No error")

        # Close must abort wave, switch OUTP OFF, and close VISA handle
        instr.write.reset_mock()
        src.close()
        close_cmds = [c.args[0] for c in instr.write.call_args_list]
        assert close_cmds == ["SOUR:WAVE:ABOR", "OUTP OFF"]
        assert src.output_on is False
        instr.close.assert_called_once()


def test_k6221_refuses_non_6221_instrument():
    wrong = MagicMock()
    wrong.query.return_value = "LSCI,MODEL340,123,1.0\n"
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(wrong)):
        with pytest.raises(ConnectionError, match="not a Keithley 6221"):
            mod.K6221WaveSource("GPIB1::12::INSTR")
    wrong.close.assert_called_once()


# ---------------------------------------------------------------------------
# Lake Shore Model 340 Passive Monitor (Model 340 Manual ch. 9)
# ---------------------------------------------------------------------------
def test_lakeshore340_monitor_refuses_model350_and_enforces_range0_without_rst():
    # Model 350 at that address must be rejected before any write
    wrong = MagicMock()
    wrong.query.return_value = "LSCI,MODEL350,999,1.0\n"
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(wrong)):
        with pytest.raises(ConnectionError, match="not a Lake Shore Model 340"):
            mod.Lakeshore340Monitor("GPIB1::12::INSTR", channel="A")
    wrong.write.assert_not_called()
    wrong.close.assert_called_once()

    # Invalid channel rejected
    with pytest.raises(ValueError, match="channel"):
        mod.Lakeshore340Monitor("GPIB1::19::INSTR", channel="Z")

    # Good Model 340 with heater_off=True: *CLS, RANGE 0 (NO loop arg!), RANGE? == 0
    ls = MagicMock()
    ls.query.side_effect = lambda cmd: {
        "*IDN?": "LSCI,MODEL340,340123,010104\n",
        "RANGE?": "0\n",
        "KRDG? B": "82.450\n",
        "RDGST? B": "16\n",
    }[cmd]
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(ls)), \
         patch.object(mod.time, "sleep"):
        mon = mod.Lakeshore340Monitor("GPIB1::19::INSTR", channel="B")
        assert mon.configure_for_monitoring(heater_off=True) == 0
        written = [c.args[0] for c in ls.write.call_args_list]
        assert written == ["*CLS", "RANGE 0"]
        assert "*RST" not in written
        assert not any("RANGE 1," in c for c in written)

        assert mon.read_temperature() == pytest.approx(82.45)
        st = mon.read_status()
        assert st == 16
        assert "underrange" in mod.describe_reading_status(st)
        assert mod.describe_reading_status(0) == ""

        # shutdown() never writes to heater
        ls.write.reset_mock()
        mon.shutdown()
        ls.write.assert_not_called()
        mon.close()
        ls.close.assert_called_once()


def test_lakeshore340_monitor_raises_if_range_stays_on_and_leaves_heater_when_unchecked():
    # Heater refuses to turn off -> must raise RuntimeError
    stuck = MagicMock()
    stuck.query.side_effect = lambda cmd: {
        "*IDN?": "LSCI,MODEL340,340123,010104\n",
        "RANGE?": "3\n",
    }[cmd]
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(stuck)), \
         patch.object(mod.time, "sleep"):
        mon = mod.Lakeshore340Monitor("GPIB1::19::INSTR")
        with pytest.raises(RuntimeError, match="Heater is NOT off"):
            mon.configure_for_monitoring(heater_off=True)

    # heater_off=False -> only *CLS, never RANGE 0, returns existing range
    passive = MagicMock()
    passive.query.side_effect = lambda cmd: {
        "*IDN?": "LSCI,MODEL340,340123,010104\n",
        "RANGE?": "4\n",
    }[cmd]
    with patch.object(mod.pyvisa, "ResourceManager", return_value=_mock_rm_returning(passive)), \
         patch.object(mod.time, "sleep"):
        mon2 = mod.Lakeshore340Monitor("GPIB1::19::INSTR")
        assert mon2.configure_for_monitoring(heater_off=False) == 4
        assert [c.args[0] for c in passive.write.call_args_list] == ["*CLS"]


# ---------------------------------------------------------------------------
# Sample geometry conversions & ASCII-safe header
# ---------------------------------------------------------------------------
def test_geometry_conversions_and_ascii_header():
    assert mod.resistivity_from_resistance(10.0, 0, 0, 0, 0) is None
    # Bar: rho = R * w * t / L
    rho_bar = mod.resistivity_from_resistance(10.0, 1, 2e-3, 1e-4, 5e-3)
    assert rho_bar == pytest.approx(10.0 * 2e-3 * 1e-4 / 5e-3)
    assert mod.sheet_resistance(rho_bar, 1e-4) == pytest.approx(rho_bar / 1e-4)
    # van der Pauw: rho = (pi / ln 2) * t * R
    rho_vdp = mod.resistivity_from_resistance(10.0, 2, 0, 1e-4, 0)
    assert rho_vdp == pytest.approx((math.pi / math.log(2.0)) * 1e-4 * 10.0)

    with pytest.raises(ValueError):
        mod.resistivity_from_resistance(10.0, 1, 0, 1e-4, 5e-3)
    with pytest.raises(ValueError):
        mod.resistivity_from_resistance(10.0, 2, 0, -1e-4, 0)
    assert mod.sheet_resistance(None, 1e-4) is None
    assert mod.sheet_resistance(1e-3, 0.0) is None

    src = MagicMock(idn="KEITHLEY 6221", address="GPIB1::13::INSTR")
    det = MagicMock(idn="SRS SR830", address="GPIB1::8::INSTR")
    th = MagicMock(idn="LSCI,MODEL340", address="GPIB1::19::INSTR", channel="A")
    settings = dict(fmod=0, harm=1, phas=0.0, rslp=1, isrc=1, icpl=0,
                    ignd=0, ilin=3, sync=1, sens=18, oflt=8, ofsl=2, rmod=1)
    params = {
        "temperature": {"heater_off": True, "interval": 2.0, "stop_low": 77.0, "stop_high": 310.0},
        "drive_description": "17.3 Hz, 100 uA peak",
        "compliance": 10.0,
        "pmark_phase": 0.0,
        "pmark_line": 3,
        "settle": 1.0,
        "geometry": {"code": 1, "width": 2e-3, "thickness": 1e-4, "length": 5e-3},
    }
    header = mod.build_log_header("Sample_A", "Op", src, det, th, settings, params)
    header.encode("ascii")  # data-file headers must stay ASCII-safe
    assert mod.DATA_COLUMNS in header
    assert "RANGE 0 sent" in header
