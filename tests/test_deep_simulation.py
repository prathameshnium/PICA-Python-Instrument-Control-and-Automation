"""
Purpose: Robustness and loop safety (Circuit Breakers).

Task Runs full measurement scripts while mocking time.sleep to prevent infinite loops. It acts as a "watchdog," forcing scripts to exit if they run too long, ensuring your while True loops don't freeze the test server.
"""
import unittest
import sys
import os
import importlib
import signal
from unittest.mock import MagicMock, patch, mock_open
import pytest


class TestDeepSimulation(unittest.TestCase):

    def setUp(self):
        self.root_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), '..'))
        if self.root_dir not in sys.path:
            sys.path.insert(0, self.root_dir)
        print(f"\n[TEST START] {self._testMethodName}", flush=True)

    def tearDown(self):
        print(f"[TEST END]   {self._testMethodName}\n", flush=True)

    # -------------------------------------------------------------------------
    # HELPER: The "Watchdog" Timer
    # -------------------------------------------------------------------------
    def _timeout_handler(self, signum, frame):
        raise TimeoutError(
            f"Test {self._testMethodName} took longer than 30s! Infinite Loop suspected.")

    def run_module_safely(self, module_name, mock_modules):
        """Imports and runs a module with a strict 30-second timeout."""
        # Preserve essential modules that pytest and other machinery rely on.
        preserved_modules = {'sys': sys.modules.get('sys'), 'warnings': sys.modules.get('warnings')}
        # Combine the provided mocks with the essential ones.
        all_mocks = {**mock_modules, **preserved_modules}
        with patch.dict('sys.modules', all_mocks):  # type: ignore
            # Set an alarm for 30 seconds (Works on Linux/GitHub Actions)
            if hasattr(signal, 'SIGALRM'):
                # Ensure any previous alarm is cleared
                signal.alarm(0)
                signal.signal(signal.SIGALRM, self._timeout_handler)
                signal.alarm(30)

            if module_name in sys.modules:
                del sys.modules[module_name]

            try:
                print(f"   -> Importing {module_name}...", flush=True)
                mod = importlib.import_module(module_name)
                if hasattr(mod, 'main'):
                    print(f"   -> Running {module_name}.main()...", flush=True)
                    mod.main()
                else:
                    print("   -> Module loaded (no main function).", flush=True)
            except Exception as e:
                if "Force Test Exit" in str(e) or isinstance(e, SystemExit):
                    print(
                        "   -> [SUCCESS] Script exited cleanly via Circuit Breaker.",
                        flush=True)
                elif isinstance(e, TimeoutError):
                    print(f"   -> [FAIL] CRITICAL TIMEOUT: {e}", flush=True)
                    raise e  # Re-raise to fail the test
                else:
                    # Anything else is a real crash in the script under test.
                    # Swallowing it let these tests pass with the module
                    # broken, so it fails the test instead.
                    print(f"   -> [FAIL] Script crashed with: {e!r}", flush=True)
                    raise

            finally:
                if hasattr(signal, 'SIGALRM'):
                    signal.alarm(0)  # Disable the alarm

    def get_circuit_breaker(self, limit=10):
        """A mock sleep that counts down and raises an error to break infinite loops."""
        def side_effect(*args, **kwargs):
            side_effect.counter += 1
            # Print a heartbeat so we know the loop is actually running
            if side_effect.counter % 2 == 0:
                print(
                    f"      [Clock] Tick {side_effect.counter}/{limit}...",
                    flush=True)

            if side_effect.counter >= limit:
                print("      [Clock] Limit reached! Forcing exit.", flush=True)
                raise Exception("Force Test Exit")

        side_effect.counter = 0
        return side_effect
    # =========================================================================
    # TESTS
    # =========================================================================
    @pytest.mark.usefixtures("mock_tkinter")
    def test_01_k2400_iv_backend(self):
        # GLOBAL PATCH for sleep is critical here
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(5))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)

        with patch('pymeasure.instruments.keithley.Keithley2400') as MockInst:
            spy = MockInst.return_value
            spy.id = "KEITHLEY INSTRUMENTS INC.,MODEL 2400,1,C32"
            spy.voltage = 1.23
            # The script now uses argparse, so we patch sys.argv
            test_args = ['-m', '--filename', 'test_file', '--range', '100', '--step', '10']
            with patch('sys.argv', test_args), \
                 patch('pandas.DataFrame.to_csv'):
                self.run_module_safely(
                    "pica.keithley.k2400.Instrument_Control.IV_K2400_Loop_Instrument_Control", {})
                spy.enable_source.assert_called()

    @pytest.mark.usefixtures("mock_tkinter")
    def test_02_lakeshore_backend(self):
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(15))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pyvisa.ResourceManager') as MockRM:
            spy = MockRM.return_value.open_resource.return_value
            spy.query.side_effect = [
                "LSCI,MODEL350,0,0"] + ["10.0", "300.0"] * 20

            with patch('builtins.input', side_effect=['10', '300', '10', '350']), \
                 patch('builtins.open', mock_open()), \
                 patch('matplotlib.pyplot.show'):
                self.run_module_safely("pica.lakeshore.Instrument_Control.T_Control_L350_Simple_Instrument_Control", {})

    @pytest.mark.usefixtures("mock_tkinter")
    def test_03_k6517b_pyro_backend(self):
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(10))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pymeasure.instruments.keithley.Keithley6517B') as MockInst:
            spy = MockInst.return_value
            spy.id = "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A14/700x"
            spy.current = 1.23e-9
            with patch('pandas.DataFrame.to_csv'):
                self.run_module_safely(
                    "pica.keithley.k6517b.Pyroelectricity.Instrument_Control."
                    "Current_K6517B_Simple_Instrument_Control", {})
            spy.write.assert_called()          # not refused by its name

    @pytest.mark.usefixtures("mock_tkinter")
    def test_04_lcr_keysight_backend(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch('os.path.expanduser', return_value=tmpdir), \
             patch('pymeasure.instruments.agilent.AgilentE4980'), \
             patch('pyvisa.ResourceManager') as MockRM:
            mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(5))
            mock_sleep.start()
            self.addCleanup(mock_sleep.stop)

            visa_spy = MockRM.return_value.open_resource.return_value
            visa_spy.query.return_value = "0.5"
            with patch('pandas.DataFrame.to_csv'):
                self.run_module_safely(
                    "pica.keysight.Instrument_Control.CV_KE4980A_Simple_Instrument_Control", {})

    @pytest.mark.usefixtures("mock_tkinter")
    def test_05_delta_simple(self):
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(10))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pyvisa.ResourceManager') as MockRM:
            MockRM.return_value.open_resource.return_value
            inputs = ['0', '1e-5', '1e-6', 'test_file', 'y', 'y']
            with patch('builtins.input', side_effect=inputs), \
                 patch('pandas.DataFrame.to_csv'):
                self.run_module_safely("pica.keithley.delta_mode.Instrument_Control.Delta_K6221_K2182_Simple_Instrument_Control", {})

    @pytest.mark.usefixtures("mock_tkinter")
    def test_06_delta_sensing(self):
        with patch('pyvisa.ResourceManager') as MockRM:
            mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(10))
            mock_sleep.start()
            self.addCleanup(mock_sleep.stop)

            inst = MockRM.return_value.open_resource.return_value
            inst.query.return_value = "+1.23E-5"
            inputs = ['10', '300', '10', 'test_file', 'y']
            with patch('builtins.input', side_effect=inputs), \
                 patch('pandas.DataFrame.to_csv'):
                try:
                    self.run_module_safely(
                        "pica.keithley.delta_mode.Instrument_Control.Delta_K6221_K2182_L350_T_Sensing_Instrument_Control", {})
                except ModuleNotFoundError:
                    print("   [SKIP] Module not found, skipping.")

    @pytest.mark.usefixtures("mock_tkinter")
    def test_07_lockin_backend(self):
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(5))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pyvisa.ResourceManager') as MockRM:
            spy = MockRM.return_value.open_resource.return_value

            # Replies in the exact order Comms_SR830_Instrument_Control
            # queries them under --identify: *IDN?, then SETTINGS_QUERIES,
            # then the two status bytes.
            spy.query.side_effect = [
                "SRS,SR830,s/n12345,ver1.07",  # *IDN?
                "1",          # FMOD?  internal
                "1000.000",   # FREQ?
                "1",          # HARM?
                "0.100",      # SLVL?
                "0.00",       # PHAS?
                "1",          # RSLP?
                "0",          # ISRC?  A
                "0",          # ICPL?  AC
                "1",          # IGND?  ground
                "3",          # ILIN?  both notches
                "0",          # SYNC?  off
                "20",         # SENS?  10 mV/nA
                "9",          # OFLT?  300 ms
                "1",          # OFSL?  12 dB/oct
                "1",          # RMOD?  normal
                "0",          # LIAS?
                "0",          # ERRS?
            ]
            with patch.object(
                    sys, 'argv',
                    ['Comms_SR830_Instrument_Control.py', '--identify',
                     '--address', 'GPIB0::8::INSTR']):
                self.run_module_safely(
                    "pica.lockin.sr830.Instrument_Control."
                    "Comms_SR830_Instrument_Control", {})

    @pytest.mark.usefixtures("mock_tkinter")
    def test_08_combined_2400_2182(self):
        # THIS WAS THE TEST CAUSING THE HANG
        # We suspect input mismatch or resource opening hang.
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(10))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pyvisa.ResourceManager') as MockRM, \
             patch('pymeasure.instruments.keithley.Keithley2400'):
            rm = MockRM.return_value
            k2182_spy = MagicMock()
            k2182_spy.assert_trigger = MagicMock()
            rm.open_resource.return_value = k2182_spy
            k2182_spy.query.return_value = "1.234E-06, 0.000E+00"

            # Add extra inputs just in case the script asks for more than expected
            inputs = ['10', '1', 'test_file', 'y', 'y', 'y', 'y']
            with patch('builtins.input', side_effect=inputs), \
                 patch('pandas.DataFrame.to_csv'):
                self.run_module_safely(
                    "pica.keithley.k2400_2182.Instrument_Control.IV_K2400_K2182_Instrument_Control", {})

    @pytest.mark.usefixtures("mock_tkinter")
    def test_09_poling(self):
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(5))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pymeasure.instruments.keithley.Keithley6517B') as MockInst:
            MockInst.return_value.id = "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A14/700x"
            inputs = ['100', '10', 'y']
            with patch('builtins.input', side_effect=inputs):
                self.run_module_safely(
                    "pica.keithley.k6517b.Pyroelectricity.Instrument_Control.Poling_K6517B_Instrument_Control", {})
            MockInst.return_value.write.assert_called()

    @pytest.mark.usefixtures("mock_tkinter")
    def test_10_high_resistance(self):
        with patch('pymeasure.instruments.keithley.Keithley6517B') as Mock6517:
            mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(5))
            mock_sleep.start()
            self.addCleanup(mock_sleep.stop)

            spy = Mock6517.return_value
            spy.id = "KEITHLEY INSTRUMENTS INC.,MODEL 6517B,1,A14/700x"
            spy.resistance = 1.23e12  # Provide a mock resistance

            # Correct inputs for: start_v, stop_v, steps, delay, filename
            inputs = ['-10', '10', '5', '0.1', 'test_file']

            with patch('builtins.input', side_effect=inputs), \
                 patch('builtins.open', mock_open()):
                self.run_module_safely("pica.keithley.k6517b.High_Resistance.Instrument_Control.IV_K6517B_Simple_Instrument_Control", {})
            spy.write.assert_called()

    @pytest.mark.usefixtures("mock_tkinter")
    def test_12_k197a_monitor_backend(self):
        # The 197A is pre-SCPI: no *IDN?, so the mock only needs a canned
        # reading string for the bare read() the module does.
        mock_sleep = patch('time.sleep', side_effect=self.get_circuit_breaker(5))
        mock_sleep.start()
        self.addCleanup(mock_sleep.stop)
        with patch('pyvisa.ResourceManager') as MockRM:
            spy = MockRM.return_value.open_resource.return_value
            spy.read.return_value = "NDCV+1.23456E-3"

            import tempfile
            with tempfile.TemporaryDirectory() as tmpdir:
                test_args = [
                    '-m',
                    '--address', 'GPIB0::7::INSTR',
                    '--function', 'DC volts',
                    '--range', 'auto',
                    '--interval', '1.0',
                    '--duration', '0',
                    '--sample', 'test_sample',
                    '--path', tmpdir,
                ]
                with patch('sys.argv', test_args):
                    self.run_module_safely(
                        "pica.keithley.k197a.Instrument_Control.Monitor_K197A_Instrument_Control", {})
                spy.write.assert_any_call("F0R0X")

    @pytest.mark.usefixtures("mock_tkinter")
    def test_11_gpib_scanner(self):
        with patch('pyvisa.ResourceManager') as MockRM:
            rm = MockRM.return_value
            rm.list_resources.return_value = ('GPIB0::24::INSTR',)
            try:
                import pica.utils.GPIB_Instrument_Scanner_GUI as scanner
                if hasattr(scanner, 'GpibScannerGUI'):
                    print("   -> Verified: Import successful", flush=True)
            except ImportError:
                pass

if __name__ == '__main__':
    unittest.main()
