"""
Module: Current_K6517B_Simple_Instrument_Control.py
Purpose: Command-line script for Current K6517B Simple Instrument Control.
Legacy name: Current_K6517B_Simple_Backend_v10.py (old file-series tag v10)
"""

import math
import os
import time
import pandas as pd
from pymeasure.instruments.keithley import Keithley6517B

K6517B_OVERFLOW = 9.9e37


def _parse_current(raw_current):
    """Parse Keithley 6517B current reading, mapping None/non-finite/overflow to NaN."""
    if raw_current is None:
        return float("nan")
    val = float(raw_current)
    if not math.isfinite(val) or abs(val) >= K6517B_OVERFLOW:
        return float("nan")
    return val


def _readback_output_off(keithley):
    """Query :OUTP? if supported to confirm HV output is OFF."""
    query_fn = getattr(keithley, "ask", None) or getattr(keithley, "query", None)
    if not callable(query_fn):
        return True
    try:
        resp = str(query_fn(":OUTP?")).strip().upper()
    except Exception:
        return False
    if resp in ("0", "OFF", "0.0", "FALSE"):
        return True
    if resp in ("1", "ON", "1.0", "TRUE"):
        return False
    try:
        return float(resp) == 0.0
    except (TypeError, ValueError):
        return False


def main(visa_address="GPIB1::27::INSTR", output_path="demo_data.dat"):
    time_data = []
    current_data = []
    keithley = None

    try:
        keithley = Keithley6517B(visa_address)
        time.sleep(0.5)
        k_idn = str(keithley.id or "").strip()
        if "6517" not in k_idn.upper():
            raise ConnectionError(
                f"Instrument at {visa_address} answered {k_idn!r}, not a Keithley 6517B.")
        print(f"Connected to: {k_idn}")

        # Ensure HV source is at 0 V and OFF before releasing Zero Check
        keithley.write(":SOUR:VOLT:LEV 0")
        keithley.write(":OUTP OFF")
        time.sleep(0.2)
        keithley.measure_current()
        keithley.write("CURR:RANG:AUTO ON")
        keithley.write("SYST:ZCH OFF")
        time.sleep(0.5)

        print("Starting measurement... Press Ctrl+C to stop.")
        start_time = time.time()

        while True:
            elapsed_time = time.time() - start_time
            current = _parse_current(keithley.current)
            time_data.append(elapsed_time)
            current_data.append(current)
            print(f"Time: {elapsed_time:.2f} | Current: {current} A")
            time.sleep(2)

    except KeyboardInterrupt:
        print("\nMeasurement stopped by User.")
    except Exception as e:
        print(f"Error: {e}")
    finally:
        if time_data and current_data:
            try:
                data_df = pd.DataFrame({"Timestamp": time_data, "Current (A)": current_data})
                with open(output_path, "w", newline="", encoding="utf-8") as fh:
                    data_df.to_csv(fh, index=False)
                    fh.flush()
                    os.fsync(fh.fileno())
                print(f"Data saved to file: {output_path}")
            except Exception as save_err:
                print(f"Warning: Failed to save data: {save_err}")

        if keithley is not None:
            try:
                time.sleep(0.2)
                keithley.write(":SOUR:VOLT:LEV 0")
                keithley.write(":OUTP OFF")
                keithley.write(":SYST:ZCH ON")
                keithley.shutdown()
                if not _readback_output_off(keithley):
                    print("CRITICAL: Keithley 6517B :OUTP? did not confirm OFF!")
                else:
                    print("Keithley closed (HV OFF, Zero Check ON).")
            except Exception as shut_err:
                print(f"Warning: Keithley shutdown failed: {shut_err}")
                for cmd in (":SOUR:VOLT:LEV 0", ":OUTP OFF", ":SYST:ZCH ON"):
                    try:
                        keithley.write(cmd)
                    except Exception:
                        pass
            finally:
                adapter = getattr(keithley, "adapter", None)
                if adapter is not None:
                    try:
                        adapter.close()
                    except Exception:
                        pass


if __name__ == "__main__":
    main()
