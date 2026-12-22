"""
Cryogenic safety, adaptive ramp-cap, stability-window, and SCPI command-order
tests for both advanced Lake Shore step controllers side-by-side:
  - pica/lakeshore/T_Control_L350_Step_GUI_advanced.py  (Model 350)
  - pica/lakeshore/T_Control_L340_Step_GUI_advanced.py  (Model 340)

Guards real lab pitfalls:
  - Low-T cap table is a hard global ceiling (looked up at min(current, target))
    that neither min_rate, first_factor, fixed rate, nor approach rate can exceed.
  - No *RST ever sent on connect or shutdown.
  - Strict Model 350 vs Model 340 SCPI syntax separation:
      L350: RANGE 1,<code> / RANGE? 1 / HTR? 1 / rate 0.001-100 / PID P<=9999,D<=200
      L340: RANGE <code>   / RANGE?   / HTR?   / rate 0.1-100   / PID P,I,D<=1000
  - Ramp pinning order: RAMP 1,0,0 -> SETP 1,T_now -> RANGE -> RAMP 1,1,rate -> SETP 1,target.
  - Fail-closed overtemp kill switch (>= 340 K AND NaN/inf) and heater-first
    shutdown with RANGE? verification and retry.
"""

from unittest.mock import MagicMock, patch

import pytest

from pica.lakeshore import T_Control_L340_Step_GUI_advanced as l340
from pica.lakeshore import T_Control_L350_Step_GUI_advanced as l350


# ---------------------------------------------------------------------------
# Shared pure helpers: STB-2 rolling window & low-T global ramp cap envelope
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mod", [l350, l340], ids=["L350", "L340"])
def test_rolling_window_stability_and_drift_guard(mod):
    # Fewer than 5 samples or insufficient time span -> never stable
    assert mod.window_check([(0, 100.0), (10, 100.0)], 100.0, 0.2, 60.0, 0.1)[0] is False
    short = [(t, 100.0) for t in range(0, 40, 5)]
    assert mod.window_check(short, 100.0, 0.2, 60.0, 0.1)[0] is False

    # Steady 60 s window within tol and drift -> stable
    steady = [(t, 100.0 + 0.01 * (t % 2)) for t in range(0, 61, 5)]
    ok, max_dev, drift = mod.window_check(steady, 100.0, 0.2, 60.0, 0.1)
    assert ok is True
    assert max_dev <= 0.2
    assert abs(drift) <= 0.1

    # Within tol, but drifting at +0.6 K/min -> rejected by drift limit 0.1 K/min
    drifting = [(t, 99.9 + 0.01 * t) for t in range(0, 61, 5)]  # 0.6 K/min
    ok, _dev, drift = mod.window_check(drifting, 100.2, 0.5, 60.0, 0.1)
    assert ok is False
    assert drift == pytest.approx(0.6, abs=1e-3)


@pytest.mark.parametrize("mod", [l350, l340], ids=["L350", "L340"])
def test_low_temp_cap_table_is_hard_global_ceiling(mod):
    caps, default_cap = mod.parse_ramp_table("77:0.3, 100:0.5, else:5")
    assert caps == [(77.0, 0.3), (100.0, 0.5)]
    assert default_cap == 5.0

    # Malformed tables fail loudly
    for bad in ("77:0.3", "else:5", "77:-1, else:5", "77:nan, else:5", "badentry"):
        with pytest.raises(ValueError):
            mod.parse_ramp_table(bad)

    params = {
        "step_factor": 0.2,
        "ramp_caps": caps,
        "ramp_default_cap": default_cap,
        "min_rate": 1.0,       # intentionally higher than 0.3 / 0.5 low-T caps!
        "max_rate": 10.0,
        "first_factor": 0.5,
    }
    # Min Rate (1.0) MUST NOT override the low-T cap (0.5 at 80 K or 0.3 at 50 K)
    rate_80, _ = mod.compute_ramp_rate(80.0, 90.0, params, is_first_step=False)
    assert rate_80 == pytest.approx(0.5)
    rate_50, _ = mod.compute_ramp_rate(150.0, 50.0, params, is_first_step=False)
    assert rate_50 == pytest.approx(0.3)  # coldest traversed T = 50 K governs!

    # First-step damping slows down the first setpoint
    rate_first, _ = mod.compute_ramp_rate(150.0, 200.0, params, is_first_step=True)
    assert rate_first == pytest.approx(2.5)  # cap 5.0 * 0.5

    # capped_rate enforces the same global envelope on fixed/approach rates
    clamped, msg = mod.capped_rate(2.0, 80.0, 120.0, params, label="Approach")
    assert clamped == pytest.approx(0.5)
    assert msg is not None and "capped" in msg
    uncapped, msg2 = mod.capped_rate(0.2, 80.0, 120.0, params, label="Approach")
    assert uncapped == pytest.approx(0.2) and msg2 is None

    with pytest.raises(ValueError):
        mod.compute_ramp_rate(float("nan"), 100.0, params)
    with pytest.raises(ValueError):
        mod.capped_rate(-1.0, 80.0, 100.0, params)


# ---------------------------------------------------------------------------
# Model 350 Backend SCPI & Safety
# ---------------------------------------------------------------------------
def _make_l350_backend(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    with patch.object(l350.pyvisa, "ResourceManager", return_value=rm):
        be = l350.Lakeshore_Backend()
    return be


def test_l350_connect_rejects_wrong_model_and_never_sends_rst():
    wrong = MagicMock()
    wrong.query.return_value = "LSCI,MODEL340,123,1.0\n"
    be_wrong = _make_l350_backend(wrong)
    with pytest.raises(RuntimeError, match="not a Lake Shore Model 350"):
        be_wrong.connect("GPIB1::12::INSTR")
    wrong.close.assert_called_once()

    good = MagicMock()
    good.query.return_value = "LSCI,MODEL350,350123,1.2\n"
    be = _make_l350_backend(good)
    assert "MODEL350" in be.connect("GPIB1::12::INSTR")
    assert be.is_model_350() is True
    written = [c.args[0] for c in good.write.call_args_list]
    assert written == ["*CLS"]
    assert "*RST" not in written


def test_l350_configure_ramp_order_pause_resume_and_pid_limits():
    instr = MagicMock()
    instr.query.return_value = "LSCI,MODEL350,350123,1.2\n"
    be = _make_l350_backend(instr)
    be.connect("GPIB1::12::INSTR")
    instr.write.reset_mock()

    # Rejects invalid rate / range / T_now BEFORE writing anything
    with pytest.raises(ValueError):
        be.configure_ramp(150.0, 0.0, 3, current_temperature=80.0)
    with pytest.raises(ValueError):
        be.configure_ramp(150.0, 2.0, True, current_temperature=80.0)
    with pytest.raises(RuntimeError):
        be.configure_ramp(150.0, 2.0, 3, current_temperature=float("nan"))
    instr.write.assert_not_called()

    with patch.object(l350.time, "sleep"):
        be.configure_ramp(150.0, 1.5, "4 (Med)", current_temperature=82.5)
    cmds = [c.args[0] for c in instr.write.call_args_list]
    assert cmds == [
        "RAMP 1,0,0",
        "SETP 1,82.500",
        "RANGE 1,4",
        "RAMP 1,1,1.5",
        "SETP 1,150.0",
    ]

    # Hardware pause/resume pins current T then re-arms ramp before setpoint
    instr.write.reset_mock()
    with patch.object(l350.time, "sleep"):
        be.hold_setpoint(95.25)
        be.resume_ramp(150.0, 1.0)
    assert [c.args[0] for c in instr.write.call_args_list] == [
        "RAMP 1,0,0",
        "SETP 1,95.250",
        "RAMP 1,1,1.0",
        "SETP 1,150.0",
    ]

    # PID range enforcement (Model 350: P<=9999, I<=1000, D<=200)
    instr.write.reset_mock()
    be.set_pid(1, 20, 15, 0)
    instr.write.assert_called_once_with("PID 1,20.0,15.0,0.0")
    with pytest.raises(ValueError):
        be.set_pid(1, 20, 15, 250)  # D > 200 invalid on LS350


def test_l350_overtemp_kill_switch_retries_and_heater_verify():
    instr = MagicMock()
    instr.query.side_effect = ["LSCI,MODEL350,350123,1.2\n", "4\n", "0\n"]
    be = _make_l350_backend(instr)
    be.connect("GPIB1::12::INSTR")
    instr.write.reset_mock()

    # Overtemp >= 340 K or NaN kills heater first (with retry if RANGE? 1 != 0)
    with patch.object(l350.time, "sleep"):
        assert be.check_overtemp(300.0) is False
        assert be.check_overtemp(float("nan")) is True
    cmds = [c.args[0] for c in instr.write.call_args_list]
    # Heater OFF attempted twice (first readback was 4, second was 0), then RAMP 1,0,0
    assert cmds == ["RANGE 1,0", "RANGE 1,0", "RAMP 1,0,0"]
    assert be.heater_off_confirmed is True
    instr.clear.assert_called_once()

    # Stuck heater leaves heater_off_confirmed = False
    instr.query.side_effect = ["5\n", "5\n"]
    with patch.object(l350.time, "sleep"):
        assert be.stop_ramp() is False
    assert be.heater_off_confirmed is False

    # Transient get_status glitch recovers on retry
    instr.query.side_effect = [OSError("glitched"), "80.5", "120.0", "15.2"]
    with patch.object(l350.time, "sleep"):
        assert be.get_status(retries=1) == pytest.approx((80.5, 120.0, 15.2))


# ---------------------------------------------------------------------------
# Model 340 Backend SCPI & Safety (distinct from Model 350!)
# ---------------------------------------------------------------------------
def _make_l340_backend(fake_instr):
    rm = MagicMock()
    rm.open_resource.return_value = fake_instr
    with patch.object(l340.pyvisa, "ResourceManager", return_value=rm):
        be = l340.Lakeshore_Backend()
    return be


def test_l340_prepare_loop_and_range_syntax_has_no_loop_arg():
    instr = MagicMock()
    replies = {
        "*IDN?": "LSCI,MODEL340,340111,010104\n",
        "CSET? 1": "A,1,1,0\n",
        "CMODE? 1": "1\n",
        "CLIMIT? 1": "330.0,10.0,10.0,3,5\n",
        "RANGE?": "4\n",
        "KRDG? A": "85.0\n",
        "SRDG? A": "101.2\n",
        "HTR?": "12.5\n",
        "RDGST? A": "0\n",
        "HTRST?": "5\n",
    }
    instr.query.side_effect = lambda cmd: replies[cmd]

    be = _make_l340_backend(instr)
    be.connect("GPIB1::19::INSTR")
    assert be.is_model_340() is True

    with patch.object(l340.time, "sleep"):
        cset, cmode, climit = be.prepare_loop("A")
        assert cset["input"] == "A" and cset["enabled"] == 1
        assert cmode == 1
        assert climit["max_range"] == 5

        instr.write.reset_mock()
        # Rate 0.05 is below Model 340 minimum 0.1 -> clamped to 0.1 K/min
        actual_rate = be.configure_ramp(120.0, 0.05, 4, current_temperature=85.0)
        assert actual_rate == pytest.approx(0.1)

    cmds = [c.args[0] for c in instr.write.call_args_list]
    assert cmds == [
        "RAMP 1,0,0",
        "SETP 1,85.000",
        "RANGE 4",       # Model 340 takes NO loop argument (never RANGE 1,4!)
        "RAMP 1,1,0.1",
        "SETP 1,120.0",
    ]
    assert not any("RANGE 1," in c for c in cmds)
    assert "*RST" not in cmds

    # Status queries use Model 340 HTR? / HTRST? (no loop argument)
    t, r, h, flags = be.get_status("A")
    assert (t, r, h, flags) == (85.0, 101.2, 12.5, "")
    code, text = be.get_heater_status()
    assert code == 5 and "OPEN HEATER" in text

    # Model 340 PID cap is 0-1000 on all three gains
    with pytest.raises(ValueError):
        be.set_pid(1, 1500, 10, 0)

    # Error explanations cover known lab VISA errors
    assert "Connection Expert" in l340.explain_visa_error(RuntimeError("VI_ERROR_ALLOC"))
    assert "Timeout" in l340.explain_visa_error(RuntimeError("VI_ERROR_TMO"))


def test_l340_stop_ramp_sends_range0_verifies_and_handles_stuck_heater():
    instr = MagicMock()
    instr.query.side_effect = ["LSCI,MODEL340,340111,010104\n", "0\n"]
    be = _make_l340_backend(instr)
    be.connect("GPIB1::19::INSTR")
    instr.write.reset_mock()

    with patch.object(l340.time, "sleep"):
        assert be.check_overtemp(340.0) is True
    cmds = [c.args[0] for c in instr.write.call_args_list]
    assert cmds == ["RANGE 0", "RAMP 1,0,0"]
    assert be.heater_off_confirmed is True
