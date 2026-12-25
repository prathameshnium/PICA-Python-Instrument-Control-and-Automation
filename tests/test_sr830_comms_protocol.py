"""
Manual-grounded SCPI protocol tests for the standalone SR830 communication
module (pica/lockin/sr830/Instrument_Control/Comms_SR830_Instrument_Control.py).

Guards documented SRS SR830 Manual ch. 5 rules:
  - OUTX 1 must be sent before *IDN? (otherwise GPIB queries time out), AND
    re-sent after *RST (a precaution: p. 5-19 says *RST keeps it).
  - Non-SR830 *IDN? is rejected and closed before SLVL or AUXV (+/-10.5 V) can
    ever be written to another instrument.
  - build_set_command() validates all 19 settable SR830 mnemonics against the
    manual's exact bounds and integer code tables (including AUXV comma form).
  - Atomic SNAP? 1,2,3,4 raises ValueError on truncated replies rather than
    returning garbage; LIAS?/ERRS? bit decoding covers all documented flags.
"""

from unittest.mock import MagicMock, patch

import pytest

from pica.lockin.sr830.Instrument_Control import Comms_SR830_Instrument_Control as sr


def _mock_rm_with(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    return rm


# ---------------------------------------------------------------------------
# build_set_command() — SR830 Manual ch. 5 bounds & code tables
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("key,value,expected_cmd", [
    ("fmod", "0", "FMOD 0"),
    ("fmod", "1", "FMOD 1"),
    ("freq", "17.3", "FREQ 17.3"),
    ("slvl", "0.5", "SLVL 0.5"),
    ("phas", "-180.25", "PHAS -180.25"),
    ("harm", "2", "HARM 2"),
    ("rslp", "1", "RSLP 1"),
    ("isrc", "3", "ISRC 3"),
    ("icpl", "0", "ICPL 0"),
    ("ignd", "1", "IGND 1"),
    ("ilin", "3", "ILIN 3"),
    ("sync", "1", "SYNC 1"),
    ("sens", "26", "SENS 26"),
    ("oflt", "19", "OFLT 19"),
    ("ofsl", "3", "OFSL 3"),
    ("rmod", "2", "RMOD 2"),
    ("auxv1", "-2.5", "AUXV 1,-2.5000"),
    ("auxv4", "10.5", "AUXV 4,10.5000"),
])
def test_build_set_command_valid_sr830_mnemonics(key, value, expected_cmd):
    cmd, desc = sr.build_set_command(key, value)
    assert cmd == expected_cmd
    assert key in desc


@pytest.mark.parametrize("key,bad_val", [
    ("unknown_key", "1"),
    ("fmod", "2"),
    ("fmod", "-1"),
    ("fmod", "abc"),
    ("freq", "0.0001"),
    ("freq", "102001"),
    ("slvl", "0.001"),
    ("slvl", "5.1"),
    ("phas", "-361"),
    ("phas", "730"),
    ("harm", "0"),
    ("harm", "20000"),
    ("harm", "bad"),
    ("sens", "27"),
    ("oflt", "20"),
    ("auxv2", "10.6"),
    ("auxv3", "-10.6"),
    ("auxv1", "notnum"),
])
def test_build_set_command_rejects_out_of_manual_range(key, bad_val):
    with pytest.raises(ValueError):
        sr.build_set_command(key, bad_val)


# ---------------------------------------------------------------------------
# SR830Backend: OUTX 1 ordering, IDN safety gate, *RST re-selects OUTX 1
# ---------------------------------------------------------------------------
def test_sr830_backend_outx1_before_idn_and_refuses_wrong_device():
    events = []
    instr = MagicMock()
    instr.write.side_effect = lambda cmd: events.append(("W", cmd))

    def fake_query(cmd):
        events.append(("Q", cmd))
        return "Stanford_Research_Systems,SR830,s/n555,ver1.07\n"

    instr.query.side_effect = fake_query
    with patch.object(sr.pyvisa, "ResourceManager", return_value=_mock_rm_with(instr)):
        be = sr.SR830Backend("GPIB1::8::INSTR")

    assert events[:2] == [("W", "OUTX 1"), ("Q", "*IDN?")]
    assert "SR830" in be.idn

    # Wrong instrument rejected and closed before any setting write can happen
    wrong = MagicMock()
    wrong.query.return_value = "LSCI,MODEL350,123,1.0\n"
    with patch.object(sr.pyvisa, "ResourceManager", return_value=_mock_rm_with(wrong)):
        with pytest.raises(ConnectionError, match="not an SR830"):
            sr.SR830Backend("GPIB1::12::INSTR")
    wrong.close.assert_called_once()


def test_sr830_backend_reset_restores_outx1_and_snap_validates_tuple():
    replies = {
        "*IDN?": "Stanford_Research_Systems,SR830,s/n555,ver1.07\n",
        "FMOD?": "1\n", "FREQ?": "1000.0\n", "HARM?": "1\n", "SLVL?": "0.100\n",
        "PHAS?": "0.00\n", "RSLP?": "1\n", "ISRC?": "0\n", "ICPL?": "0\n",
        "IGND?": "0\n", "ILIN?": "3\n", "SYNC?": "0\n", "SENS?": "18\n",
        "OFLT?": "8\n", "OFSL?": "2\n", "RMOD?": "1\n",
        "LIAS?": "9\n",   # bit 0 (INPUT/RESRV overload) + bit 3 (Reference unlock)
        "ERRS?": "32\n",  # bit 5 (GPIB error)
        "SNAP? 1,2,3,4": "1.0E-3,2.0E-3,2.236E-3,63.43\n",
        "OAUX? 1": "0.1", "OAUX? 2": "0.2", "OAUX? 3": "0.3", "OAUX? 4": "0.4",
        "OUTR? 1": "1.0E-3",
        "OUTP? 3": "2.236E-3",
    }
    instr = MagicMock()
    instr.query.side_effect = lambda cmd: replies[cmd]

    with patch.object(sr.pyvisa, "ResourceManager", return_value=_mock_rm_with(instr)), \
         patch.object(sr.time, "sleep"):
        be = sr.SR830Backend("GPIB1::8::INSTR")
        settings = be.read_settings()
        assert settings["freq"] == pytest.approx(1000.0)
        assert settings["sens"] == 18

        lines = sr.describe_settings(settings)
        assert any("1000.0000 Hz" in ln for ln in lines)
        header = sr.build_log_header(
            sr.MODULE_NAME, sr.PROGRAM_VERSION, "Sample_A", "Op",
            be.idn, be.address, settings, 0.5,
        )
        header.encode("ascii")
        assert "X (V),Y (V),R (V),Theta (deg)" in header

        lias, errs = be.read_status()
        assert sr.decode_status_byte(lias, sr.LIA_STATUS_BITS) == [
            "INPUT/RESRV overload", "Reference unlock"
        ]
        assert sr.decode_status_byte(errs, sr.ERROR_STATUS_BITS) == ["GPIB error"]
        assert sr.decode_status_byte(0, sr.LIA_STATUS_BITS) == ["none"]

        assert be.snap() == pytest.approx((1e-3, 2e-3, 2.236e-3, 63.43))
        assert be.read_aux_inputs() == pytest.approx([0.1, 0.2, 0.3, 0.4])
        assert be.read_display(1) == pytest.approx(1e-3)
        assert be.read_single(3) == pytest.approx(2.236e-3)

        # apply_setting & auto_function & reset (must re-send OUTX 1 after *RST!)
        instr.write.reset_mock()
        be.apply_setting("auxv1", "1.25")
        be.auto_function("AGAN")
        be.reset()
        assert [c.args[0] for c in instr.write.call_args_list] == [
            "AUXV 1,1.2500", "AGAN", "*RST", "OUTX 1"
        ]

        # Truncated SNAP? reply raises ValueError rather than IndexError/garbage
        instr.query.side_effect = lambda _cmd: "1.0E-3,2.0E-3\n"
        with pytest.raises(ValueError, match="Malformed SNAP"):
            be.snap()
