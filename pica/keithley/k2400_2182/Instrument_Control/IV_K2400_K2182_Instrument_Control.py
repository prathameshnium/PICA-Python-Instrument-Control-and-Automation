"""
Module: IV_K2400_K2182_Backend_v1.py
Purpose: GUI module for IV K2400 K2182 Backend v1.
"""

# -------------------------------------------------------------------------------
# Name:        IV_K2400_K2182_Backend
# Purpose:     IV Measurement using Keithley 2400 (Source) & 2182 (Voltmeter)
# Author:      Prathamesh Deshmukh
# Created:     31/10/2022
# Updated:     21/11/2025 (JOSS Refactor)
# -------------------------------------------------------------------------------

import math
import numpy as np
import matplotlib.pyplot as plt
import time
import pyvisa
import pandas as pd
from pymeasure.instruments.keithley import Keithley2400


class IV_Combined_Backend:
    """
    Backend logic for performing I-V sweeps using:
    - Keithley 2400 SourceMeter (Current Source)
    - Keithley 2182 Nanovoltmeter (Voltage Measure)
    """

    def __init__(self):
        self.rm = None
        self.k2182 = None
        self.k2400 = None
        self.results = {'I': [], 'V': []}
        self._k2182_cfg = (2, 0.1)

    def configure_voltmeter(self, num_readings=2, interval=0.1):
        """Configures the K2182/2182A for polled :READ? measurements."""
        if not self.k2182:
            return
        n_pts = int(num_readings)
        delay_s = float(interval)
        self.k2182.timeout = max(15000, int((n_pts * (delay_s + 0.5) + 5.0) * 1000))
        self.k2182.write("*RST")
        try:
            self.k2182.query("*OPC?")  # Manual p. 12-12: wait for *RST completion
        except Exception:
            if hasattr(self.k2182, "clear"):
                try:
                    self.k2182.clear()
                except Exception:
                    pass
            time.sleep(1.0)
        self.k2182.write("*CLS")
        self.k2182.write(":INIT:CONT OFF; :ABOR")
        self.k2182.write(":SENS:FUNC 'VOLT:DC'")
        self.k2182.write(":SENS:CHAN 1")
        self.k2182.write(":SENS:VOLT:CHAN1:RANG:AUTO ON")
        self.k2182.write(":FORM:ELEM READ")
        self.k2182.write(":TRIG:SOUR IMM")
        self.k2182.write(":TRIG:COUN 1")
        self.k2182.write(f":TRIG:DEL {float(interval):g}")
        self.k2182.write(f":SAMP:COUN {int(num_readings)}")
        self._k2182_cfg = (int(num_readings), float(interval))
        for _ in range(10):
            try:
                _err = str(self.k2182.query(":SYST:ERR?")).strip()
            except Exception:
                break
            if not _err or _err.startswith("0") or "no error" in _err.lower():
                break

    def connect_instruments(self, k2400_addr="GPIB1::24::INSTR", k2182_addr="GPIB::7"):
        """Initializes connection to the instruments."""
        try:
            self.rm = pyvisa.ResourceManager()

            # Connect K2182
            self.k2182 = self.rm.open_resource(k2182_addr)
            self.k2182.timeout = 15000  # 15 s (PyVISA takes milliseconds)
            self.configure_voltmeter()

            # Connect K2400
            self.k2400 = Keithley2400(k2400_addr)
            time.sleep(1)  # Allow settling
            print("Instruments Connected.")
        except Exception as e:
            print(f"Error connecting to instruments: {e}")
            raise

    def configure_source(self, compliance_voltage=210, current_range=1e-3):
        """Configures the K2400 source parameters."""
        if not self.k2400:
            return
        self.k2400.reset()
        self.k2400.apply_current()
        self.k2400.source_current_range = current_range
        time.sleep(0.5)
        self.k2400.compliance_voltage = compliance_voltage
        self.k2400.source_current = 0
        self.k2400.enable_source()
        time.sleep(1)

    def read_voltage(self):
        """Reads mean voltage from K2182/2182A via polled :TRAC:CLE + :READ?."""
        try:
            self.k2182.write(":TRAC:CLE")
            voltages = self.k2182.query_ascii_values(":READ?")
        except Exception as exc:
            if hasattr(self.k2182, "clear"):
                try:
                    self.k2182.clear()
                except Exception:
                    pass
            try:
                self.k2182.write(":ABOR")
            except Exception:
                pass
            err_detail = ""
            prev_timeout = getattr(self.k2182, "timeout", None)
            try:
                self.k2182.timeout = 2000
                err_detail = (
                    f" (K2182 :SYST:ERR?: "
                    f"{str(self.k2182.query(':SYST:ERR?')).strip()})"
                )
            except Exception:
                pass
            finally:
                if prev_timeout is not None:
                    try:
                        self.k2182.timeout = prev_timeout
                    except Exception:
                        pass
            raise RuntimeError(
                f"K2182/2182A :READ? failed: {exc}{err_detail}"
            ) from exc

        if (
            not voltages
            or len(voltages) == 0
            or any((not math.isfinite(v) or abs(v) >= 9.9e37) for v in voltages)
        ):
            return float("nan")
        return float(sum(voltages) / len(voltages))

    def measure_point(self, current_val, num_readings=2, interval=0.1):
        """Performs a single point measurement."""
        if not self.k2400 or not self.k2182:
            return 0.0

        # Set Source
        self.k2400.ramp_to_current(current_val)
        time.sleep(0.5)

        # Update sample/delay settings only if they differ from configured values
        cfg = (int(num_readings), float(interval))
        if cfg != self._k2182_cfg:
            self.k2182.timeout = max(15000, int((cfg[0] * (cfg[1] + 0.5) + 5.0) * 1000))
            self.k2182.write(f":TRIG:DEL {cfg[1]:g}")
            self.k2182.write(f":SAMP:COUN {cfg[0]}")
            self._k2182_cfg = cfg

        v_avg = self.read_voltage()

        # Store results
        self.results['I'].append(current_val)
        self.results['V'].append(v_avg)
        print(f"I: {current_val:.3e} A | V: {v_avg:.4e} V")

        return v_avg

    def run_sweep(self, start_i, stop_i, step_i, filename):
        """Executes the full sweep loop."""
        currents = np.arange(start_i, stop_i, step_i)
        print(f"Starting sweep: {len(currents)} points.")

        for i_val in currents:
            self.measure_point(i_val)

        # Save Data
        df = pd.DataFrame(self.results)
        try:
            # Use a relative path or a safe default for portability
            save_path = f"{filename}.txt"
            df.to_csv(save_path, sep='\t', index=False)
            print(f"Data saved to {save_path}")
        except Exception as e:
            print(f"Error saving file: {e}")

    def shutdown(self):
        """Safely turns off instruments."""
        if self.k2400:
            try:
                self.k2400.shutdown()
            except Exception:
                pass
        if self.k2182:
            try:
                self.k2182.write("*rst")
            except Exception:
                pass
            finally:
                try:
                    self.k2182.close()
                except Exception:
                    pass
        print("Shutdown complete.")


def main():
    """
    Main execution entry point.
    Protected by __name__ check to prevent execution during import/testing.
    """
    # Get User Input
    try:
        # In tests, these inputs are mocked.
        # We provide defaults or catch errors to ensure robustness.
        filename = input("Enter filename: ") or "test_data"
    except (EOFError, KeyboardInterrupt):
        filename = "test_abort"

    backend = IV_Combined_Backend()

    try:
        # Hardcoded GPIB addresses for standalone run
        backend.connect_instruments()
        backend.configure_source()

        # Example Loop (0 to 1mA)
        backend.run_sweep(0, 1e-3, 0.1e-3, filename)

        # Plotting
        if len(backend.results['V']) > 0:
            plt.plot(
                backend.results['V'],
                backend.results['I'],
                'o-g',
                label='Data')
            plt.xlabel('Voltage (V)')
            plt.ylabel('Current (A)')
            plt.title('IV Curve')
            plt.legend()
            plt.show()

    except Exception as e:
        print(f"Runtime Error: {e}")
    finally:
        backend.shutdown()


if __name__ == "__main__":
    main()
