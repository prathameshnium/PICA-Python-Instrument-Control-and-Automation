"""
Purpose: Structure and pure-logic checks for standalone Instrument_Control
backend scripts and the Keithley output parser.
"""

import inspect
import os
import sys
from unittest.mock import patch

import pytest

# Setup path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


# ---------------------------------------------------------------------------
# 1. LCR Meter Backend (Keysight E4980A C-V standalone script)
# ---------------------------------------------------------------------------
def test_lcr_backend_structure():
    with patch('pyvisa.ResourceManager'), patch('pyvisa.resources.MessageBasedResource'):
        from pica.keysight.Instrument_Control import (
            CV_KE4980A_Simple_Instrument_Control as lcr_module,
        )

    assert inspect.isclass(lcr_module.E4980ALink)
    assert inspect.isclass(lcr_module.CVWorker)
    assert callable(lcr_module.main)

    # Default USER INPUT block must pass the script's own validation cleanly.
    validated = lcr_module.validate_params(lcr_module.params_from_user_input())
    assert validated["freqs"] == [1000.0]
    assert len(validated["waveform"]) > 0
    assert validated["clamped"] is False


# ---------------------------------------------------------------------------
# 2. Delta Mode Backend (Keithley 6221 + 2182 standalone script)
# ---------------------------------------------------------------------------
def test_delta_backend_structure():
    with patch('pyvisa.ResourceManager'):
        from pica.keithley.delta_mode.Instrument_Control import (
            Delta_K6221_K2182_Simple_Instrument_Control as delta_module,
        )

    assert callable(delta_module.run_delta_measurement)
    assert delta_module.DELTA_CURRENT > 0


# ---------------------------------------------------------------------------
# 3. Data Parsing Test
# ---------------------------------------------------------------------------
def test_keithley_data_parser():
    """
    Tests the utility function that parses comma-separated scientific notation strings.
    This is a functional test, not just a structural one.
    """
    from pica.utils.parser import parse_keithley_output

    # Test case 1: Standard scientific notation
    raw_string_1 = "+1.2345E-06,+2.5000E+00"
    expected_1 = [1.2345e-6, 2.5]
    assert parse_keithley_output(raw_string_1) == expected_1, "Failed on standard scientific notation."

    # Test case 2: Negative values and different spacing
    raw_string_2 = "-5.0E-03, -1.0E+01"
    expected_2 = [-0.005, -10.0]
    assert parse_keithley_output(raw_string_2) == expected_2, "Failed on negative values."

    # Test case 3: Single value
    raw_string_3 = "+3.14159E+00"
    expected_3 = [3.14159]
    assert parse_keithley_output(raw_string_3) == expected_3, "Failed on single value."

    # Test case 4: Malformed string (should raise ValueError)
    with pytest.raises(ValueError):
        parse_keithley_output("1.23, NOT_A_NUMBER")


# ---------------------------------------------------------------------------
# 4. Keithley 2400 Backend (I-V Loop standalone script)
# ---------------------------------------------------------------------------
def test_k2400_backend_structure():
    with patch('pyvisa.ResourceManager'):
        from pica.keithley.k2400.Instrument_Control import (
            IV_K2400_Loop_Instrument_Control as k2400_module,
        )

    assert callable(k2400_module.main)
    assert callable(k2400_module.validate_k2400_source)

    # Valid source point passes; over-power point is rejected.
    k2400_module.validate_k2400_source(0.01, 10.0)
    with pytest.raises(ValueError):
        k2400_module.validate_k2400_source(1.0, 200.0)
