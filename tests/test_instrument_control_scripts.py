"""
Behavioral, safety, and SCPI-command tests for standalone Instrument_Control
and interface-check scripts.
"""

import importlib
import math
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest


# ============================================================================
# 1. Lake Shore 350 Driver Class
# Target: pica/keithley/k6517b/High_Resistance/Instrument_Control/
#         IV_K6517B_L350_T_Control_Instrument_Control.py
# ============================================================================
def test_lakeshore_driver_logic():
    """
    Tests the Lakeshore350 class commands without connecting to a real instrument.
    Verifies *RST is never sent on connect/clear (preserves cryogenic sensor
    curves and PID state) while *CLS and RANGE 1,0 are sent.
    """
    module_name = (
        "pica.keithley.k6517b.High_Resistance.Instrument_Control."
        "IV_K6517B_L350_T_Control_Instrument_Control"
    )
    module = importlib.import_module(module_name)

    with patch("pyvisa.ResourceManager") as MockRM:
        mock_instr = MagicMock()
        MockRM.return_value.open_resource.return_value = mock_instr
        mock_instr.query.return_value = "LSCI,MODEL350,12345,1.0"

        lakeshore = module.Lakeshore350("GPIB::12")

        lakeshore.reset_and_clear()
        written = [c.args[0] for c in mock_instr.write.call_args_list if c.args]
        assert "*RST" not in written
        mock_instr.write.assert_any_call("*CLS")
        mock_instr.write.assert_any_call("RANGE 1,0")

        lakeshore.set_setpoint(1, 300)
        mock_instr.write.assert_any_call("SETP 1,300")

        lakeshore.setup_heater(1, 1, 2)
        lakeshore.setup_ramp(1, 10, True)

        mock_instr.query.return_value = "295.5"
        assert lakeshore.get_temperature("A") == 295.5

        lakeshore.close()
        mock_instr.close.assert_called_once()


# ============================================================================
# 2. Pyroelectric Measurement Script (Keithley 6517B + Lake Shore 350)
# Target: pica/keithley/k6517b/Pyroelectricity/Instrument_Control/
#         Pyroelectric_K6517B_Working_Instrument_Control.py
# ============================================================================
def test_pyroelectric_parse_current_and_output_readback():
    module = importlib.import_module(
        "pica.keithley.k6517b.Pyroelectricity.Instrument_Control."
        "Pyroelectric_K6517B_Working_Instrument_Control"
    )

    # Real pico/femtoampere readings preserved; overflow/NaN/None -> NaN
    assert module._parse_current(1.25e-14) == pytest.approx(1.25e-14)
    assert math.isnan(module._parse_current(None))
    assert math.isnan(module._parse_current(float("nan")))
    assert math.isnan(module._parse_current(float("inf")))
    assert math.isnan(module._parse_current(9.91e37))
    assert math.isnan(module._parse_current(-9.9e37))

    # :OUTP? readback fails closed on ON, error, or garbage
    k_off = MagicMock()
    k_off.ask.return_value = "0"
    assert module._readback_output_off(k_off) is True

    k_on = MagicMock()
    k_on.ask.return_value = "1"
    assert module._readback_output_off(k_on) is False

    k_err = MagicMock()
    k_err.ask.side_effect = OSError("bus timeout")
    assert module._readback_output_off(k_err) is False

    k_garbage = MagicMock()
    k_garbage.ask.return_value = "UNKNOWN"
    assert module._readback_output_off(k_garbage) is False


def test_pyroelectric_safe_shutdown_ls350_verifies_and_retries():
    module = importlib.import_module(
        "pica.keithley.k6517b.Pyroelectricity.Instrument_Control."
        "Pyroelectric_K6517B_Working_Instrument_Control"
    )

    with patch.object(module.time, "sleep"):
        # Clean shutdown: RANGE 1,0 + RAMP 1,0,0 + RANGE? 1 == 0 + close
        ls = MagicMock()
        ls.query.return_value = "0"
        assert module._safe_shutdown_ls350(ls) == []
        written = [c.args[0] for c in ls.write.call_args_list]
        assert "RANGE 1,0" in written
        assert "RAMP 1,0,0" in written
        assert "*RST" not in written
        ls.query.assert_called_with("RANGE? 1")
        ls.close.assert_called_once()

        # Stuck heater: RANGE? 1 still returns 4 after retry -> reports error, still closes
        ls_stuck = MagicMock()
        ls_stuck.query.side_effect = ["4", "4"]
        errs = module._safe_shutdown_ls350(ls_stuck)
        assert any("still 4" in e for e in errs)
        assert [c.args[0] for c in ls_stuck.write.call_args_list].count("RANGE 1,0") == 2
        ls_stuck.close.assert_called_once()


def test_pyroelectric_safe_shutdown_keithley_zeros_hv_and_enables_zero_check():
    module = importlib.import_module(
        "pica.keithley.k6517b.Pyroelectricity.Instrument_Control."
        "Pyroelectric_K6517B_Working_Instrument_Control"
    )

    k = MagicMock()
    k.ask.return_value = "0"
    assert module._safe_shutdown_keithley(k) == []
    written = [c.args[0] for c in k.write.call_args_list]
    assert written[:3] == [":SOUR:VOLT:LEV 0", ":OUTP OFF", ":SYST:ZCH ON"]
    k.shutdown.assert_called_once()
    k.adapter.close.assert_called_once()

    # Even if shutdown() raises and :OUTP? still reads ON, adapter closes and error is reported
    k_bad = MagicMock()
    k_bad.shutdown.side_effect = RuntimeError("shutdown failed")
    k_bad.ask.return_value = "1"
    errs = module._safe_shutdown_keithley(k_bad)
    assert any("shutdown()" in e for e in errs)
    assert any("did not confirm OFF" in e for e in errs)
    k_bad.adapter.close.assert_called_once()


# ============================================================================
# 3. Pyroelectric Visualization Script
# Target: pica/keithley/k6517b/Pyroelectricity/Instrument_Control/
#         PyroDataVisualization_Simple_Instrument_Control.py
# ============================================================================
def test_visualization_script_plots_three_panels_and_ignores_comments(tmp_path):
    """
    Verifies main() reads a pyroelectric CSV (ignoring '#' metadata headers)
    and populates all three subplots (T vs time, I vs time, I vs T), and exits
    cleanly without plotting when the file dialog is cancelled.
    """
    module = importlib.import_module(
        "pica.keithley.k6517b.Pyroelectricity.Instrument_Control."
        "PyroDataVisualization_Simple_Instrument_Control"
    )

    csv_file = tmp_path / "pyro.csv"
    csv_file.write_text(
        "# Sample: Test\n"
        "Time (s),Temperature (K),Current (A)\n"
        "0.0,300.0,1.0e-12\n"
        "1.0,305.0,2.5e-12\n",
        encoding="utf-8",
    )

    # Cancelled dialog exits cleanly without creating plots
    mock_root = MagicMock()
    with patch.object(module.tkinter, "Tk", return_value=mock_root), \
         patch.object(module.filedialog, "askopenfilename", return_value=""), \
         patch.object(module.plt, "subplots") as mock_subplots:
        module.main()
    mock_root.withdraw.assert_called_once()
    mock_root.destroy.assert_called_once()
    mock_subplots.assert_not_called()

    # Selected CSV creates 3 subplots and animate() renders all 3 panels
    captured = {}

    def fake_func_animation(fig, func, **kwargs):
        captured["animate"] = func
        return MagicMock()

    mock_root2 = MagicMock()
    axs = [MagicMock(), MagicMock(), MagicMock()]
    fig = MagicMock()
    with patch.object(module.tkinter, "Tk", return_value=mock_root2), \
         patch.object(module.filedialog, "askopenfilename", return_value=str(csv_file)), \
         patch.object(module.plt, "style"), \
         patch.object(module.plt, "subplots", return_value=(fig, axs)), \
         patch.object(module.plt, "gcf", return_value=fig), \
         patch.object(module.plt, "tight_layout"), \
         patch.object(module.plt, "show") as mock_show, \
         patch.object(module, "FuncAnimation", side_effect=fake_func_animation), \
         patch.object(module.pd, "read_csv", wraps=pd.read_csv) as spy_read_csv:
        module.main()
        captured["animate"](0)

    spy_read_csv.assert_called_once_with(str(csv_file), comment="#")
    mock_show.assert_called_once()
    for ax, expected_title in zip(axs, ("T vs time", "I vs time", "I vs T")):
        ax.clear.assert_called_once()
        ax.plot.assert_called_once()
        ax.scatter.assert_called_once()
        ax.set_title.assert_called_once_with(expected_title, fontsize=13)


# ============================================================================
# 4. GPIB/VISA Interface Check Script
# Target: pica/utils/GPIB_VISA_InterfaceTest_Simple_Instrument_Control.py
# ============================================================================
def test_gpib_scanner_skips_protected_serial_and_secondary_addresses(capsys):
    """
    Verifies the VISA connection check skips protected GPIB address 10
    (Novocontrol Alpha-AN), serial ports (ASRL*), and secondary GPIB addresses,
    probes normal GPIB instruments with *IDN?, handles per-instrument errors
    without aborting, and never closes the shared ResourceManager singleton.
    """
    module = importlib.import_module(
        "pica.utils.GPIB_VISA_InterfaceTest_Simple_Instrument_Control"
    )

    assert module.should_skip_resource("GPIB0::10::INSTR") is not None
    assert module.should_skip_resource("ASRL3::INSTR") is not None
    assert module.should_skip_resource("GPIB0::12::1::INSTR") is not None
    assert module.should_skip_resource("GPIB0::24::INSTR") is None

    mock_ok = MagicMock()
    mock_ok.query.return_value = "Keithley Instruments, Model 2400\n"

    def open_side_effect(addr):
        if addr == "GPIB0::24::INSTR":
            cm = MagicMock()
            cm.__enter__.return_value = mock_ok
            return cm
        raise OSError("timeout")

    with patch.object(module.pyvisa, "ResourceManager") as MockRM:
        rm = MockRM.return_value
        rm.list_resources.return_value = [
            "GPIB0::10::INSTR",      # protected Alpha-AN -> must NOT open
            "ASRL1::INSTR",          # serial -> must NOT open
            "GPIB0::12::1::INSTR",   # secondary GPIB -> must NOT open
            "GPIB0::24::INSTR",      # normal -> queried
            "GPIB0::27::INSTR",      # failing -> caught and scan continues
        ]
        rm.open_resource.side_effect = open_side_effect

        module.main()

    opened = [c.args[0] for c in rm.open_resource.call_args_list]
    assert opened == ["GPIB0::24::INSTR", "GPIB0::27::INSTR"]
    assert mock_ok.timeout == 2000
    mock_ok.query.assert_called_once_with("*IDN?")
    rm.close.assert_not_called()

    out = capsys.readouterr().out
    assert "Keithley Instruments, Model 2400" in out
    assert "Skipped:" in out
    assert "Error: Could not get ID." in out
    assert "Scan complete." in out
